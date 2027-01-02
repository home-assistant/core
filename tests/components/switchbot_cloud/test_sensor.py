"""Test for the switchbot_cloud sensors."""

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

from homeassistant.components.switchbot_cloud import DOMAIN
from homeassistant.components.switchbot_cloud.const import DEFAULT_SCAN_INTERVAL
from homeassistant.components.switchbot_cloud.sensor import (
    SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_WEBHOOK_ID, STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import entity_registry as er

from . import configure_integration

SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES_WITHOUT_RELAY_SWITCH_2PM = (
    SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES.copy()
)
SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES_WITHOUT_RELAY_SWITCH_2PM.pop("Relay Switch 2PM")


@pytest.mark.parametrize(
    "device_model",
    list(SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES),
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

    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.SENSOR]):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "device_model",
    list(SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES_WITHOUT_RELAY_SWITCH_2PM),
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
    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.SENSOR]):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    unique_id_list = [entity.unique_id for entity in entities]

    assert len(entities) == len(SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES[device_model])
    for target in SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES[device_model]:
        assert f"test-device-id-1_{target.key}" in unique_id_list


async def test_relay_switch_2pm_coordinator_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_list_devices,
    mock_get_status,
    mock_setup_webhook,
) -> None:
    """Test existed sensors entity with coordinator data."""
    device_model = "Relay Switch 2PM"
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
    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.SENSOR]):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    unique_id_list = [entity.unique_id for entity in entities]

    assert len(entities) == 8
    for target in SENSOR_DESCRIPTIONS_BY_DEVICE_TYPES[device_model]:
        assert f"test-device-id-1-{target.key}-1" in unique_id_list
        assert f"test-device-id-1-{target.key}-2" in unique_id_list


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

    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.SENSOR]):
        entry = await configure_integration(hass)

    # Assert no sensor entities were created for unsupported device type
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert len([e for e in entities if e.domain == "sensor"]) == 0


@pytest.mark.usefixtures("mock_setup_webhook")
@pytest.mark.parametrize("device_model", ["Plug Mini (EU)", "Plug Mini (IT)"])
async def test_plug_mini_partial_webhook(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    device_model: str,
) -> None:
    """Keep the measurements a webhook leaves out and refresh them by polling."""
    device_id = "AABBCCDDEEFF"
    mock_list_devices.return_value = [
        Device(
            deviceId=device_id,
            deviceName="Plug",
            deviceType=device_model,
            hubDeviceId=None,
        )
    ]
    status = {
        "deviceId": device_id,
        "deviceType": device_model,
        "switchStatus": 1,
        "voltage": 230,
        "power": 161.4,
        "electricCurrent": 700,
        "usedElectricity": 156639,
    }
    mock_get_status.return_value = status
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    sensors = {
        "sensor.plug_power": "161.4",
        "sensor.plug_voltage": "230",
        "sensor.plug_current": "700",
        "sensor.plug_energy": "2.61065",
    }
    assert hass.states.get("switch.plug").state == STATE_ON
    assert {key: hass.states.get(key).state for key in sensors} == sensors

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
                "switchStatus": 0,
                "timeOfSample": 1798814493469,
            },
        },
    )
    assert response.status == 200
    await hass.async_block_till_done()

    assert hass.states.get("switch.plug").state == STATE_OFF
    assert {key: hass.states.get(key).state for key in sensors} == sensors

    mock_get_status.return_value = {
        **status,
        "switchStatus": 0,
        "power": 0,
        "electricCurrent": 0,
    }
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("switch.plug").state == STATE_OFF
    assert hass.states.get("sensor.plug_power").state == "0"
    assert hass.states.get("sensor.plug_current").state == "0"
    assert hass.states.get("sensor.plug_energy").state == "2.61065"
