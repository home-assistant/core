"""Test for the switchbot_cloud binary sensors."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_load_json_array_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from switchbot_api import Device
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switchbot_cloud.binary_sensor import (
    BINARY_SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES,
)
from homeassistant.components.switchbot_cloud.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_WEBHOOK_ID, STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import entity_registry as er

from . import configure_integration


async def test_unsupported_device_type(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_list_devices,
    mock_get_status,
) -> None:
    """Test that unsupported device types do not create sensors."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="unsupported-id-1",
            deviceName="unsupported-device",
            deviceType="UnsupportedDevice",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.return_value = {}

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    # Assert no binary sensor entities were created for unsupported device type
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert len([e for e in entities if e.domain == "binary_sensor"]) == 0


@pytest.mark.usefixtures("mock_setup_webhook")
@pytest.mark.parametrize("device_model", ["Plug Mini (EU)", "Plug Mini (IT)"])
@pytest.mark.parametrize(
    ("overload", "over_temperature", "overload_state", "over_temperature_state"),
    [
        (True, False, STATE_ON, STATE_OFF),
        (False, True, STATE_OFF, STATE_ON),
        ("Warming", "Warming", STATE_ON, STATE_ON),
        ("Normal", "Normal", STATE_OFF, STATE_OFF),
    ],
)
async def test_plug_mini_warning_values(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    device_model: str,
    overload: bool | str,
    over_temperature: bool | str,
    overload_state: str,
    over_temperature_state: str,
) -> None:
    """Test the warnings accept the documented booleans and the text value."""
    device_id = "AABBCCDDEEFF"
    mock_list_devices.return_value = [
        Device(
            deviceId=device_id,
            deviceName="Plug",
            deviceType=device_model,
            hubDeviceId=None,
        )
    ]
    mock_get_status.return_value = {"deviceId": device_id, "switchStatus": 1}
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "deviceMac": device_id,
                "deviceType": device_model,
                "online": True,
                "overTemperature": over_temperature,
                "overload": overload,
                "switchStatus": 1,
            },
        },
    )
    assert response.status == 200
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.plug_overload").state == overload_state
    assert (
        hass.states.get("binary_sensor.plug_overtemperature").state
        == over_temperature_state
    )


async def test_motion_sensor_light_off_when_dim(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_setup_webhook: AsyncMock,
) -> None:
    """Test the Motion Sensor light binary sensor is off when brightness is dim."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-device-id-1",
            deviceName="test-device-name-1",
            deviceType="Motion Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.return_value = {
        "brightness": "dim",
        "deviceId": "test-device-id-1",
        "moveDetected": False,
    }

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.test_device_name_1_motion").state == "off"
    assert hass.states.get("binary_sensor.test_device_name_1_light").state == "off"


async def test_binary_sensor_unknown_when_poll_returns_empty(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_setup_webhook: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll returning no data clears binary sensor states."""
    mock_list_devices.return_value = [
        Device(
            version="V1.7",
            deviceId="contact-sensor-id",
            deviceName="contact-sensor-name",
            deviceType="Contact Sensor",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {
            "moveDetected": True,
            "brightness": "bright",
            "openState": "closed",
            "deviceId": "contact-sensor-id",
        },
        {},
    ]

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.contact_sensor_name_motion").state == "on"

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        hass.states.get("binary_sensor.contact_sensor_name_motion").state == "unknown"
    )


@pytest.mark.parametrize(
    "device_type",
    ["Motion Sensor", "Contact Sensor", "Home Climate Panel"],
)
async def test_light_sensor_unknown_without_brightness(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_setup_webhook: AsyncMock,
    device_type: str,
) -> None:
    """Test the shared light sensor is unknown when brightness is missing."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-device-id-1",
            deviceName="test-device-name-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.return_value = {
        "deviceId": "test-device-id-1",
        "moveDetected": False,
    }

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.test_device_name_1_light").state == "unknown"


@pytest.mark.parametrize(
    "device_model",
    list(BINARY_SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES),
)
async def test_no_coordinator_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_list_devices,
    mock_get_status,
    mock_setup_webhook,
    device_model,
) -> None:
    """Test existed sensors entity are unknown without coordinator data."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-device-id-1",
            deviceName="test-device-name-1",
            deviceType=device_model,
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = None

    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "device_model",
    list(BINARY_SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES),
)
async def test_coordinator_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_list_devices,
    mock_get_status,
    mock_setup_webhook,
    device_model,
) -> None:
    """Test existed sensors entity with coordinator data."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="test-device-id-1",
            deviceName="test-device-name-1",
            deviceType=device_model,
            hubDeviceId="test-hub-id",
        ),
    ]

    json_data = await async_load_json_array_fixture(hass, "sensor_status.json", DOMAIN)

    mock_get_status.side_effect = [
        item for item in json_data if item.get("deviceType") == device_model
    ]
    with patch(
        "homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    unique_id_list = [entity.unique_id for entity in entities]

    assert len(entities) == len(
        BINARY_SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES[device_model]
    )
    for target in BINARY_SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES[device_model]:
        assert f"test-device-id-1_{target.key}" in unique_id_list


@pytest.mark.usefixtures("mock_setup_webhook")
@pytest.mark.parametrize("device_model", ["Plug Mini (EU)", "Plug Mini (IT)"])
async def test_plug_mini_warnings_survive_polling(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    device_model: str,
) -> None:
    """Keep the webhook-only warnings on after a poll until a webhook clears them."""
    device_id = "AABBCCDDEEFF"
    mock_list_devices.return_value = [
        Device(
            deviceId=device_id,
            deviceName="Plug",
            deviceType=device_model,
            hubDeviceId=None,
        )
    ]
    mock_get_status.return_value = {
        "deviceId": device_id,
        "deviceType": device_model,
        "switchStatus": 1,
    }
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    client = await hass_client_no_auth()

    async def send_webhook(warning: str) -> None:
        response = await client.post(
            f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}",
            json={
                "eventType": "changeReport",
                "eventVersion": "1",
                "context": {
                    "deviceMac": device_id,
                    "deviceType": device_model,
                    "online": True,
                    "switchStatus": 1,
                    "overload": warning,
                    "overTemperature": warning,
                },
            },
        )
        assert response.status == 200
        await hass.async_block_till_done()

    def assert_warnings(state: str) -> None:
        assert hass.states.get("binary_sensor.plug_overload").state == state
        assert hass.states.get("binary_sensor.plug_overtemperature").state == state

    await send_webhook("Warming")
    assert_warnings(STATE_ON)

    mock_get_status.reset_mock()
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_status.assert_awaited_once()
    assert_warnings(STATE_ON)

    await send_webhook("Normal")
    assert_warnings(STATE_OFF)
