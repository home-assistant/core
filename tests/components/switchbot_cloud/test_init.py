"""Tests for the SwitchBot Cloud integration init."""

import asyncio
from datetime import timedelta
from json import JSONDecodeError
from unittest.mock import AsyncMock, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_cloud_connection_status,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from switchbot_api import (
    Device,
    PowerState,
    Remote,
    SwitchBotAuthenticationError,
    SwitchBotConnectionError,
    SwitchBotDeviceOfflineError,
    SwitchBotDeviceRequestError,
)

from homeassistant.components import cloud
from homeassistant.components.cloud import CloudNotAvailable
from homeassistant.components.switchbot_cloud import (
    MOTION_BRIGHTNESS_REFRESH_INTERVAL,
    SwitchBotAPI,
)
from homeassistant.components.switchbot_cloud.const import (
    CONF_CLOUDHOOK_URL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from homeassistant.components.switchbot_cloud.coordinator import SwitchBotCoordinator
from homeassistant.components.webhook import DOMAIN as WEBHOOK_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_API_TOKEN,
    CONF_WEBHOOK_ID,
    EVENT_HOMEASSISTANT_START,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers.entity_component import async_update_entity

from . import configure_integration

from tests.components.cloud import mock_cloud

CLOUDHOOK_URL = "https://hooks.nabu.casa/ABCD"

MOTION_SENSOR_1_ENTITY_ID = "binary_sensor.motion_sensor_name_1_motion"
LIGHT_SENSOR_1_ENTITY_ID = "binary_sensor.motion_sensor_name_1_light"
MOTION_SENSOR_2_ENTITY_ID = "binary_sensor.motion_sensor_name_2_motion"
LIGHT_SENSOR_2_ENTITY_ID = "binary_sensor.motion_sensor_name_2_light"
BATTERY_SENSOR_2_ENTITY_ID = "sensor.motion_sensor_name_2_battery"


def _water_detector() -> Device:
    """Return a webhook-manageable device (Water Detector)."""
    return Device(
        version="V1.0",
        deviceId="water-detector-1",
        deviceName="water-detector-name-1",
        deviceType="Water Detector",
        hubDeviceId="test-hub-id",
    )


def _motion_webhook(
    device_mac: str, detection_state: str, time_of_sample: int
) -> dict[str, object]:
    """Return a Motion Sensor webhook payload."""
    return {
        "eventType": "changeReport",
        "eventVersion": "1",
        "context": {
            "battery": 60,
            "brightness": "bright",
            "detectionState": detection_state,
            "deviceMac": device_mac,
            "deviceType": "WoPresence",
            "timeOfSample": time_of_sample,
        },
    }


@pytest.fixture
def mock_list_devices():
    """Mock list_devices."""
    with patch.object(SwitchBotAPI, "list_devices") as mock_list_devices:
        yield mock_list_devices


@pytest.fixture
def mock_get_status():
    """Mock get_status."""
    with patch.object(SwitchBotAPI, "get_status") as mock_get_status:
        yield mock_get_status


@pytest.fixture
def mock_get_webook_configuration():
    """Mock get_status."""
    with patch.object(
        SwitchBotAPI, "get_webook_configuration"
    ) as mock_get_webook_configuration:
        yield mock_get_webook_configuration


@pytest.fixture
def mock_delete_webhook():
    """Mock get_status."""
    with patch.object(SwitchBotAPI, "delete_webhook") as mock_delete_webhook:
        yield mock_delete_webhook


@pytest.fixture
def mock_setup_webhook():
    """Mock get_status."""
    with patch.object(SwitchBotAPI, "setup_webhook") as mock_setup_webhook:
        yield mock_setup_webhook


async def test_setup_entry_success(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test successful setup of entry."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Remote(
            version="V1.0",
            deviceId="air-conditonner-id-1",
            deviceName="air-conditonner-name-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
        Device(
            version="V1.0",
            deviceId="plug-id-1",
            deviceName="plug-name-1",
            deviceType="Plug",
            hubDeviceId="test-hub-id",
        ),
        Remote(
            version="V1.0",
            deviceId="plug-id-2",
            deviceName="plug-name-2",
            remoteType="DIY Plug",
            hubDeviceId="test-hub-id",
        ),
        Remote(
            version="V1.0",
            deviceId="meter-pro-1",
            deviceName="meter-pro-name-1",
            deviceType="MeterPro(CO2)",
            hubDeviceId="test-hub-id",
        ),
        Remote(
            version="V1.0",
            deviceId="hub2-1",
            deviceName="hub2-name-1",
            deviceType="Hub 2",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="vacuum-1",
            deviceName="vacuum-name-1",
            deviceType="K10+",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.return_value = {"power": PowerState.ON.value}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    mock_list_devices.assert_called_once()
    mock_get_status.assert_called()
    mock_get_webook_configuration.assert_called_once()
    mock_delete_webhook.assert_called_once()
    mock_setup_webhook.assert_called_once()


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (SwitchBotAuthenticationError, ConfigEntryState.SETUP_ERROR),
        (SwitchBotConnectionError, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_entry_fails_when_listing_devices(
    hass: HomeAssistant,
    error: Exception,
    state: ConfigEntryState,
    mock_list_devices,
    mock_get_status,
) -> None:
    """Test error handling when list_devices in setup of entry."""
    mock_list_devices.side_effect = error
    entry = await configure_integration(hass)
    assert entry.state is state

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    mock_list_devices.assert_called_once()
    mock_get_status.assert_not_called()


async def test_setup_entry_auth_failed_starts_reauth(
    hass: HomeAssistant, mock_list_devices: AsyncMock
) -> None:
    """Test an authentication error during setup starts a reauth flow."""
    mock_list_devices.side_effect = SwitchBotAuthenticationError
    entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_setup_entry_fails_when_refreshing(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test error handling in get_status in setup of entry."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-id",
            deviceName="test-name",
            deviceType="Plug",
            hubDeviceId="test-hub-id",
        )
    ]
    mock_get_status.side_effect = SwitchBotConnectionError
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    mock_list_devices.assert_called_once()
    mock_get_status.assert_called()


async def test_refresh_auth_failed_starts_reauth(
    hass: HomeAssistant, mock_list_devices: AsyncMock, mock_get_status: AsyncMock
) -> None:
    """Test an authentication error when refreshing a device starts a reauth flow."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-id",
            deviceName="test-name",
            deviceType="Plug",
            hubDeviceId="test-hub-id",
        )
    ]
    mock_get_status.side_effect = SwitchBotAuthenticationError
    entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_posting_to_webhook(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test handler webhook call."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="vacuum-1",
            deviceName="vacuum-name-1",
            deviceType="K10+",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.return_value = {"power": PowerState.ON.value}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)

    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    # fire webhook
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {"deviceType": "...", "deviceMac": "vacuum-1"},
        },
    )

    await hass.async_block_till_done()

    mock_setup_webhook.assert_called_once()


async def test_motion_sensor_webhook_uses_status_brightness(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Motion Sensor webhook uses brightness from the status API."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"brightness": "dim", "moveDetected": False, "deviceId": "motion-sensor-1"},
        {"brightness": "dim", "moveDetected": True, "deviceId": "motion-sensor-1"},
        {"brightness": "dim", "moveDetected": True, "deviceId": "motion-sensor-1"},
        {"brightness": "dim", "moveDetected": False, "deviceId": "motion-sensor-1"},
        {"brightness": "bright", "moveDetected": True, "deviceId": "motion-sensor-1"},
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID
    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "off"
    assert mock_get_status.call_count == 1

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    # The webhook reports motion and a stale "bright" brightness.
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "bright",
                "detectionState": "DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456789,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"
    assert mock_get_status.call_count == 2

    # A repeated DETECTED webhook within the throttle interval uses the
    # cached brightness and defers its status refresh.
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "bright",
                "detectionState": "DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456795,
            },
        },
    )

    assert hass.states.get(light_entity_id).state == "off"
    assert mock_get_status.call_count == 2

    # Once the throttle interval expires, the deferred refresh runs without
    # waiting for another webhook.
    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(light_entity_id).state == "off"
    assert mock_get_status.call_count == 3

    # On motion cleared, the status is refreshed again.
    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "bright",
                "detectionState": "NOT_DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456820,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "off"
    assert mock_get_status.call_count == 4

    # A bright status is reflected when motion is detected again.
    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "dim",
                "detectionState": "DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456850,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "on"
    assert mock_get_status.call_count == 5


async def test_motion_sensor_webhook_clears_cached_brightness(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test successful status responses without brightness clear the cache."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {
            "brightness": "bright",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
        {"moveDetected": True, "deviceId": "motion-sensor-1"},
        {"moveDetected": False, "deviceId": "motion-sensor-1"},
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID
    assert hass.states.get(light_entity_id).state == "on"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "unknown"

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "NOT_DETECTED", 123456790),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "unknown"


async def test_motion_sensor_webhook_without_cached_brightness_uses_unknown(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test stale webhook brightness is cleared when the cache is empty."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"deviceId": "motion-sensor-1", "moveDetected": False},
        SwitchBotConnectionError,
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID
    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "unknown"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "unknown"
    assert hass.config_entries.flow.async_progress() == []


async def test_motion_sensor_webhook_queues_deferred_refreshes(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test deferred brightness refreshes are queued fairly across sensors."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="motion-sensor-2",
            deviceName="motion-sensor-name-2",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    statuses = {
        "motion-sensor-1": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
        "motion-sensor-2": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-2",
        },
    }

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        return statuses[device_id]

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    light_entity_1 = LIGHT_SENSOR_1_ENTITY_ID
    light_entity_2 = LIGHT_SENSOR_2_ENTITY_ID
    assert hass.states.get(light_entity_1).state == "off"
    assert hass.states.get(light_entity_2).state == "off"

    mock_get_status.reset_mock()
    statuses["motion-sensor-1"]["brightness"] = "bright"
    statuses["motion-sensor-2"]["brightness"] = "bright"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(light_entity_1).state == "on"
    assert [call.args[0] for call in mock_get_status.call_args_list] == [
        "motion-sensor-1"
    ]

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-2", "DETECTED", 123456790),
    )
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456791),
    )
    await asyncio.sleep(0)

    assert hass.states.get(light_entity_2).state == "off"
    assert [call.args[0] for call in mock_get_status.call_args_list] == [
        "motion-sensor-1"
    ]

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.sleep(0)

    assert hass.states.get(light_entity_2).state == "on"
    assert [call.args[0] for call in mock_get_status.call_args_list] == [
        "motion-sensor-1",
        "motion-sensor-2",
    ]

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [call.args[0] for call in mock_get_status.call_args_list] == [
        "motion-sensor-1",
        "motion-sensor-2",
        "motion-sensor-1",
    ]


async def test_motion_sensor_webhook_cancels_deferred_refresh_on_unload(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloaded entries cancel deferred brightness refreshes."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    statuses = {
        "motion-sensor-1": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
    }

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        return statuses[device_id]

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    mock_get_status.reset_mock()
    statuses["motion-sensor-1"]["brightness"] = "bright"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_get_status.call_count == 1

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456790),
    )
    await asyncio.sleep(0)
    assert mock_get_status.call_count == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_get_status.call_count == 1


async def test_motion_sensor_webhook_unload_cancels_active_refresh(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test unloading cancels an active brightness request without reauth."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]

    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        refresh_started.set()
        await release_refresh.wait()
        raise SwitchBotAuthenticationError

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    release_refresh.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_get_status.call_count == 2
    assert hass.config_entries.flow.async_progress() == []


async def test_motion_sensor_webhook_auth_failure_starts_reauth(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an auth error refreshing brightness starts reauth and keeps cache."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"brightness": "dim", "moveDetected": False, "deviceId": "motion-sensor-1"},
        SwitchBotAuthenticationError,
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "bright",
                "detectionState": "DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456789,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


@pytest.mark.parametrize(
    "error",
    [
        ClientError,
        SwitchBotConnectionError,
        SwitchBotDeviceOfflineError,
        SwitchBotDeviceRequestError,
        TimeoutError,
    ],
)
async def test_motion_sensor_webhook_refresh_error_preserves_state_and_continues(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    error: type[Exception],
) -> None:
    """Test non-auth refresh errors keep cached state and do not wedge refreshes."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="motion-sensor-2",
            deviceName="motion-sensor-name-2",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    statuses = {
        "motion-sensor-1": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
        "motion-sensor-2": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-2",
        },
    }
    fail_sensor_1 = False

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        if fail_sensor_1 and device_id == "motion-sensor-1":
            raise error
        return statuses[device_id]

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_1 = MOTION_SENSOR_1_ENTITY_ID
    light_entity_1 = LIGHT_SENSOR_1_ENTITY_ID
    light_entity_2 = LIGHT_SENSOR_2_ENTITY_ID
    assert hass.states.get(motion_entity_1).state == "off"
    assert hass.states.get(light_entity_1).state == "off"

    fail_sensor_1 = True
    statuses["motion-sensor-2"].update({"brightness": "bright", "moveDetected": True})
    mock_get_status.reset_mock()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_1).state == "on"
    assert hass.states.get(light_entity_1).state == "off"
    assert hass.config_entries.flow.async_progress() == []

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-2", "DETECTED", 123456790),
    )
    await asyncio.sleep(0)

    assert hass.states.get(light_entity_2).state == "off"

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(light_entity_2).state == "on"


async def test_motion_sensor_malformed_json_preserves_queue(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test malformed JSON keeps queued brightness refreshes running."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="motion-sensor-2",
            deviceName="motion-sensor-name-2",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    counts = {"motion-sensor-1": 0, "motion-sensor-2": 0}

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        counts[device_id] += 1
        if counts[device_id] == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if device_id == "motion-sensor-1":
            refresh_started.set()
            await release_refresh.wait()
            raise JSONDecodeError("Expecting value", "", 0)
        return {"brightness": "bright", "moveDetected": True, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_1 = MOTION_SENSOR_1_ENTITY_ID
    light_entity_1 = LIGHT_SENSOR_1_ENTITY_ID
    light_entity_2 = LIGHT_SENSOR_2_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-2", "DETECTED", 123456790),
    )
    release_refresh.set()
    await asyncio.sleep(0)

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_1).state == "on"
    assert hass.states.get(light_entity_1).state == "off"
    assert hass.states.get(light_entity_2).state == "on"


async def test_motion_sensor_webhook_overlapping_deliveries(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test overlapping Motion Sensor webhooks do not apply stale updates."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]

    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            refresh_started.set()
            await release_refresh.wait()
            return {"brightness": "bright", "moveDetected": True, "deviceId": device_id}
        return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    # Start a DETECTED webhook whose status refresh is blocked.
    first_post = hass.async_create_task(
        client.post(
            f"/api/webhook/{webhook_id}",
            json={
                "eventType": "changeReport",
                "eventVersion": "1",
                "context": {
                    "battery": 60,
                    "brightness": "bright",
                    "detectionState": "DETECTED",
                    "deviceMac": "motion-sensor-1",
                    "deviceType": "WoPresence",
                    "timeOfSample": 123456789,
                },
            },
        )
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    # Motion is published immediately with the cached brightness.
    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"

    # A newer NOT_DETECTED webhook arrives and completes first.
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 60,
                "brightness": "dim",
                "detectionState": "NOT_DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456820,
            },
        },
    )
    await asyncio.sleep(0)

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "off"

    # The older status refresh completes late and must not overwrite
    # the newer motion state or brightness.
    release_refresh.set()
    await first_post
    await hass.async_block_till_done()

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "off"


async def test_motion_sensor_poll_does_not_overwrite_webhook_state(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow status poll cannot overwrite newer webhook state."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]

    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    brightness_refreshed = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            poll_started.set()
            await release_poll.wait()
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        brightness_refreshed.set()
        return {"brightness": "bright", "moveDetected": True, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(brightness_refreshed.wait(), timeout=2)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "on"

    release_poll.set()
    await hass.async_block_till_done()

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "on"


async def test_motion_sensor_refresh_restores_availability_when_brightness_unchanged(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a successful refresh restores availability with unchanged brightness."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]

    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            refresh_started.set()
            await release_refresh.wait()
            return {"brightness": "dim", "moveDetected": True, "deviceId": device_id}
        raise SwitchBotConnectionError

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID
    assert hass.states.get(light_entity_id).state == "off"

    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    await async_update_entity(hass, light_entity_id)

    assert hass.states.get(motion_entity_id).state == "unavailable"
    assert hass.states.get(light_entity_id).state == "unavailable"

    release_refresh.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"


async def test_motion_sensor_superseded_poll_failure_preserves_state(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed superseded poll does not mark the sensor unavailable."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]

    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    brightness_refreshed = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            poll_started.set()
            await release_poll.wait()
            raise SwitchBotConnectionError
        brightness_refreshed.set()
        return {"brightness": "bright", "moveDetected": True, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(brightness_refreshed.wait(), timeout=2)

    release_poll.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "on"


async def test_motion_sensor_unchanged_refresh_supersedes_manual_poll(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an unchanged brightness refresh supersedes an in-flight poll."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    refresh_returned = asyncio.Event()
    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            refresh_started.set()
            await release_refresh.wait()
            refresh_returned.set()
            return {"brightness": "dim", "moveDetected": True, "deviceId": device_id}
        poll_started.set()
        await release_poll.wait()
        raise SwitchBotConnectionError

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    update_task = asyncio.create_task(async_update_entity(hass, light_entity_id))
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    release_refresh.set()
    await asyncio.wait_for(refresh_returned.wait(), timeout=2)
    await asyncio.sleep(0)
    release_poll.set()
    await asyncio.wait_for(update_task, timeout=2)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"


async def test_motion_sensor_later_poll_after_unchanged_refresh_applies(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a later poll applies after an unchanged brightness refresh."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    refresh_returned = asyncio.Event()
    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            refresh_started.set()
            await release_refresh.wait()
            refresh_returned.set()
            return {"brightness": "dim", "moveDetected": True, "deviceId": device_id}
        poll_started.set()
        await release_poll.wait()
        return {"brightness": "bright", "moveDetected": False, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    update_task = asyncio.create_task(async_update_entity(hass, light_entity_id))
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    release_refresh.set()
    await asyncio.wait_for(refresh_returned.wait(), timeout=2)
    await asyncio.sleep(0)
    release_poll.set()
    await asyncio.wait_for(update_task, timeout=2)

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "on"


async def test_motion_sensor_older_poll_cannot_overwrite_later_refresh(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older poll cannot overwrite newer refreshed brightness."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="motion-sensor-2",
            deviceName="motion-sensor-name-2",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    statuses: dict[str, dict[str, str | int | bool]] = {
        "motion-sensor-1": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
        "motion-sensor-2": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-2",
        },
    }
    manual_poll_pending = False
    track_refresh = False
    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    refresh_returned = asyncio.Event()

    async def _get_status(device_id: str) -> dict[str, str | int | bool]:
        nonlocal manual_poll_pending
        if device_id == "motion-sensor-2" and manual_poll_pending:
            manual_poll_pending = False
            poll_started.set()
            await release_poll.wait()
            return {
                "battery": 42,
                "brightness": "dim",
                "moveDetected": False,
                "deviceId": device_id,
            }
        if device_id == "motion-sensor-2" and track_refresh:
            refresh_returned.set()
        return statuses[device_id]

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    light_entity_1 = LIGHT_SENSOR_1_ENTITY_ID
    light_entity_2 = LIGHT_SENSOR_2_ENTITY_ID
    assert hass.states.get(light_entity_1).state == "off"
    assert hass.states.get(light_entity_2).state == "off"

    statuses["motion-sensor-1"]["brightness"] = "bright"
    statuses["motion-sensor-2"]["brightness"] = "bright"
    track_refresh = True

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(light_entity_1).state == "on"

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-2", "DETECTED", 123456790),
    )
    await asyncio.sleep(0)
    assert hass.states.get(light_entity_2).state == "off"

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL - timedelta(seconds=5))
    manual_poll_pending = True
    poll_task = asyncio.create_task(async_update_entity(hass, light_entity_2))
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await asyncio.wait_for(refresh_returned.wait(), timeout=2)
    await asyncio.sleep(0)
    assert hass.states.get(light_entity_2).state == "on"

    release_poll.set()
    await asyncio.wait_for(poll_task, timeout=2)
    await hass.async_block_till_done()

    motion_entity_2 = MOTION_SENSOR_2_ENTITY_ID
    battery_entity_2 = BATTERY_SENSOR_2_ENTITY_ID
    assert hass.states.get(light_entity_2).state == "on"
    assert hass.states.get(motion_entity_2).state == "off"
    assert hass.states.get(battery_entity_2).state == "42"


async def test_motion_sensor_later_refresh_applies_over_earlier_poll(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a later refresh applies over an earlier poll result."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
        Device(
            deviceId="motion-sensor-2",
            deviceName="motion-sensor-name-2",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    statuses: dict[str, dict[str, str | int | bool]] = {
        "motion-sensor-1": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-1",
        },
        "motion-sensor-2": {
            "brightness": "dim",
            "moveDetected": False,
            "deviceId": "motion-sensor-2",
        },
    }
    manual_poll_pending = False

    async def _get_status(device_id: str) -> dict[str, str | int | bool]:
        nonlocal manual_poll_pending
        if device_id == "motion-sensor-2" and manual_poll_pending:
            manual_poll_pending = False
            return {
                "battery": 42,
                "brightness": "dim",
                "moveDetected": False,
                "deviceId": device_id,
            }
        return statuses[device_id]

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    light_entity_1 = LIGHT_SENSOR_1_ENTITY_ID
    light_entity_2 = LIGHT_SENSOR_2_ENTITY_ID
    assert hass.states.get(light_entity_2).state == "off"

    statuses["motion-sensor-1"]["brightness"] = "bright"
    statuses["motion-sensor-2"]["brightness"] = "bright"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(light_entity_1).state == "on"

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-2", "DETECTED", 123456790),
    )
    await asyncio.sleep(0)
    assert hass.states.get(light_entity_2).state == "off"

    manual_poll_pending = True
    await async_update_entity(hass, light_entity_2)
    motion_entity_2 = MOTION_SENSOR_2_ENTITY_ID
    battery_entity_2 = BATTERY_SENSOR_2_ENTITY_ID
    assert hass.states.get(light_entity_2).state == "off"
    assert hass.states.get(motion_entity_2).state == "off"
    assert hass.states.get(battery_entity_2).state == "42"

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(light_entity_2).state == "on"
    assert hass.states.get(motion_entity_2).state == "off"
    assert hass.states.get(battery_entity_2).state == "42"


async def test_motion_sensor_late_refresh_discarded_after_newer_poll(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an older brightness refresh cannot overwrite a newer poll."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | int | bool]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"brightness": "dim", "moveDetected": False, "deviceId": device_id}
        if calls == 2:
            refresh_started.set()
            await release_refresh.wait()
            return {"brightness": "dim", "moveDetected": True, "deviceId": device_id}
        return {"brightness": "bright", "moveDetected": False, "deviceId": device_id}

    mock_get_status.side_effect = _get_status
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "DETECTED", 123456789),
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=2)

    await async_update_entity(hass, LIGHT_SENSOR_1_ENTITY_ID)
    assert hass.states.get(LIGHT_SENSOR_1_ENTITY_ID).state == "on"
    assert hass.states.get(MOTION_SENSOR_1_ENTITY_ID).state == "off"

    release_refresh.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LIGHT_SENSOR_1_ENTITY_ID).state == "on"
    assert hass.states.get(MOTION_SENSOR_1_ENTITY_ID).state == "off"

    await client.post(
        f"/api/webhook/{webhook_id}",
        json=_motion_webhook("motion-sensor-1", "NOT_DETECTED", 123456790),
    )
    await asyncio.sleep(0)

    assert hass.states.get(LIGHT_SENSOR_1_ENTITY_ID).state == "on"
    assert hass.states.get(MOTION_SENSOR_1_ENTITY_ID).state == "off"


async def test_polling_is_only_disabled_after_webhook_delivery(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling stays enabled until a webhook is received."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="vacuum-1",
            deviceName="vacuum-name-1",
            deviceType="K10+",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.return_value = {
        "battery": 71,
        "deviceId": "vacuum-1",
        "onlineStatus": "online",
        "workingStatus": "Paused",
    }
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    # Validate the state is fetched initially
    entity_id = "vacuum.vacuum_name_1"
    state = hass.states.get(entity_id)
    assert state is not None

    # Change API return values and wait for update
    mock_get_status.return_value = {
        "battery": 60,
        "deviceId": "vacuum-1",
        "onlineStatus": "online",
        "workingStatus": "Paused",
    }

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Validate that the state was updated again via fetch
    state = hass.states.get(entity_id)
    assert state is not None

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 74,
                "deviceType": "WoSweeperMini",
                "deviceMac": "vacuum-1",
                "onlineStatus": "online",
                "workingStatus": "Clearing",
            },
        },
    )

    await hass.async_block_till_done()

    mock_get_status.reset_mock()
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # After receiving a webhook, no fetch should happen
    mock_get_status.assert_not_called()


async def test_motion_sensor_light_webhook_updates_state(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Motion Sensor light follows brightness refreshed after webhooks."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="motion-sensor-1",
            deviceName="motion-sensor-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {
            "brightness": "bright",
            "deviceId": "motion-sensor-1",
            "moveDetected": False,
        },
        {
            "brightness": "dim",
            "deviceId": "motion-sensor-1",
            "moveDetected": True,
        },
        {
            "brightness": "bright",
            "deviceId": "motion-sensor-1",
            "moveDetected": False,
        },
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    motion_entity_id = MOTION_SENSOR_1_ENTITY_ID
    light_entity_id = LIGHT_SENSOR_1_ENTITY_ID
    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "on"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    client = await hass_client_no_auth()

    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "brightness": "bright",
                "detectionState": "DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456789,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "on"
    assert hass.states.get(light_entity_id).state == "off"

    freezer.tick(MOTION_BRIGHTNESS_REFRESH_INTERVAL)
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "brightness": "dim",
                "detectionState": "NOT_DETECTED",
                "deviceMac": "motion-sensor-1",
                "deviceType": "WoPresence",
                "timeOfSample": 123456790,
            },
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(motion_entity_id).state == "off"
    assert hass.states.get(light_entity_id).state == "on"


async def test_setup_entry_skips_webhook_without_external_url(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test webhook registration is skipped without an external URL."""
    mock_list_devices.return_value = [
        Device(
            deviceId="vacuum-1",
            deviceName="vacuum-name-1",
            deviceType="K10+",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.return_value = {"power": PowerState.ON.value}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()

    mock_get_webook_configuration.assert_not_called()
    mock_delete_webhook.assert_not_called()
    mock_setup_webhook.assert_not_called()
    assert entry.data[CONF_WEBHOOK_ID] not in hass.data.get(WEBHOOK_DOMAIN, {})
    assert "no external URL is available" in caplog.text


async def test_setup_creates_cloudhook_when_cloud_active(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test a cloudhook is created and registered when cloud is active.

    This is the local-only-HA case: no external_url is configured, but a Nabu
    Casa subscription is active, so SwitchBot should be given the cloudhook URL.
    """
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ) as fake_create_cloudhook,
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        entry = await configure_integration(hass)
        assert entry.state is ConfigEntryState.LOADED

        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()

        # Cloudhook was created and persisted in entry.data ...
        fake_create_cloudhook.assert_called_once()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL
        # ... and registered with SwitchBot's cloud.
        mock_setup_webhook.assert_called_once_with(CLOUDHOOK_URL)


async def test_setup_survives_the_cloud_going_away(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
) -> None:
    """Test the entry still loads when the cloud goes away mid-setup.

    The connection is checked before the cloudhook is created, so it can be
    gone by the time it is used. The local URL carries it until the
    connection change listener creates the cloudhook.
    """
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            side_effect=CloudNotAvailable,
        ),
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert CONF_CLOUDHOOK_URL not in entry.data
    # SwitchBot was given the local URL to push to in the meantime
    mock_setup_webhook.assert_called_once()
    assert mock_setup_webhook.call_args[0][0].startswith(
        "https://example.com/api/webhook/"
    )


async def test_setup_reuses_persisted_cloudhook(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test a previously persisted cloudhook is reused, not recreated."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    # SwitchBot already has the cloudhook registered (so nothing to re-add).
    mock_get_webook_configuration.return_value = {"urls": [CLOUDHOOK_URL]}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_setup_webhook.return_value = {}

    # An entry that already has both a webhook id and a persisted cloudhook.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_API_TOKEN: "test-token",
            CONF_API_KEY: "test-api-key",
            CONF_WEBHOOK_ID: "test-webhook-id",
            CONF_CLOUDHOOK_URL: CLOUDHOOK_URL,
        },
        entry_id="123456",
        unique_id="123456",
    )
    entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ) as fake_create_cloudhook,
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()

        # No new cloudhook should have been created and SwitchBot's already-set
        # URL (the cloudhook) needs no re-registration.
        fake_create_cloudhook.assert_not_called()
        mock_setup_webhook.assert_not_called()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL


async def test_setup_falls_back_to_local_url_without_cloud(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test the local external URL is used when no cloud subscription exists."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with patch.object(cloud, "async_active_subscription", return_value=False):
        entry = await configure_integration(hass)
        assert entry.state is ConfigEntryState.LOADED

        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()

    assert CONF_CLOUDHOOK_URL not in entry.data
    mock_setup_webhook.assert_called_once()
    registered_url = mock_setup_webhook.call_args[0][0]
    assert registered_url.startswith("https://example.com")


async def test_cloud_connects_after_setup(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test a cloudhook is created when the cloud connects after setup.

    On a local-only install the cloud may only become available after the entry
    has already been set up; the integration must react to the connection
    change and register the cloudhook with SwitchBot.
    """
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    # Cloud is not active at setup time.
    with patch.object(cloud, "async_active_subscription", return_value=False):
        entry = await configure_integration(hass)
        assert entry.state is ConfigEntryState.LOADED
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()

    assert CONF_CLOUDHOOK_URL not in entry.data

    # Cloud becomes active and connects.
    with (
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ) as fake_create_cloudhook,
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        fake_create_cloudhook.assert_called_once()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL
        mock_setup_webhook.assert_called_with(CLOUDHOOK_URL)


async def test_setup_active_subscription_not_connected(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test no cloudhook is created while the cloud is not yet connected.

    ``async_active_subscription`` is true as soon as the user is logged in with a
    valid subscription, but ``async_create_cloudhook`` raises ``CloudNotConnected``
    until the cloud connection is established. Setup must not call it (which would
    propagate and abort setup); the connection-change listener creates the
    cloudhook once connected.
    """
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    # Subscription active, but the cloud connection is not established yet.
    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=False),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            side_effect=cloud.CloudNotConnected,
        ) as fake_create_cloudhook,
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        entry = await configure_integration(hass)
        await hass.async_block_till_done()

        # Setup completed without aborting, and no cloudhook was created.
        assert entry.state is ConfigEntryState.LOADED
        fake_create_cloudhook.assert_not_called()
        assert CONF_CLOUDHOOK_URL not in entry.data

    # Once the cloud connects, the cloudhook is created and registered.
    with (
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ) as fake_create_cloudhook,
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
    ):
        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        fake_create_cloudhook.assert_called_once()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL
        mock_setup_webhook.assert_called_with(CLOUDHOOK_URL)


async def test_cloudhook_deleted_on_entry_removal(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test the cloudhook is deleted when the config entry is removed."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
    ):
        entry = await configure_integration(hass)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL

        # Ignore the pre-create cleanup delete that happened during setup; we
        # only care that removal deletes the cloudhook.
        fake_delete_cloudhook.reset_mock()

        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

        fake_delete_cloudhook.assert_called_once_with(hass, entry.data[CONF_WEBHOOK_ID])


async def test_remove_entry_without_cloudhook_skips_delete(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test no cloudhook delete is attempted when none was created."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with (
        patch.object(cloud, "async_active_subscription", return_value=False),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
    ):
        entry = await configure_integration(hass)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert CONF_CLOUDHOOK_URL not in entry.data

        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

        fake_delete_cloudhook.assert_not_called()


async def test_remove_entry_with_cloud_unavailable(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
) -> None:
    """Test CloudNotAvailable is handled gracefully on entry removal."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_water_detector()]
    mock_get_status.return_value = {"battery": 100}
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value=CLOUDHOOK_URL,
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
            side_effect=CloudNotAvailable(),
        ),
    ):
        entry = await configure_integration(hass)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert entry.data[CONF_CLOUDHOOK_URL] == CLOUDHOOK_URL

        # Should not raise even though delete raises CloudNotAvailable.
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

        assert not hass.config_entries.async_entries("switchbot_cloud")


async def test_single_coordinator_for_multi_platform_device(
    hass: HomeAssistant, mock_list_devices: AsyncMock, mock_get_status: AsyncMock
) -> None:
    """Test that a multi-platform device creates only one coordinator."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-pm-id-1",
            deviceName="relay-switch-pm-1",
            deviceType="Relay Switch 1PM",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.return_value = {"switchStatus": 0}

    with patch(
        "homeassistant.components.switchbot_cloud.SwitchBotCoordinator",
        wraps=SwitchBotCoordinator,
    ) as coordinator_cls:
        entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert coordinator_cls.call_count == 1
