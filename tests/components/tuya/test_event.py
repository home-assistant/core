"""Test Tuya event platform."""

import base64
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from tuya_sharing import CustomerDevice, DeviceStatusRange, Manager

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_dumps

from . import TuyaNotificationHelper, initialize_entry


@pytest.fixture(autouse=True)
def platform_autouse():
    """Platform fixture."""
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.EVENT]):
        yield


@pytest.mark.freeze_time("2023-11-01 13:14:15+01:00")
@pytest.mark.usefixtures("no_quirk")
async def test_platform_setup_and_discovery(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[CustomerDevice],
    notification_helper: TuyaNotificationHelper,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test platform setup and discovery."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_devices)

    for mock_device in mock_devices:
        # Simulate an initial device update to generate events
        await notification_helper.async_send_device_update(
            mock_device, mock_device.status
        )

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "mock_device_code",
    ["sp_csr2fqitalj5o0tq"],
)
@pytest.mark.parametrize(
    ("entity_id", "dpcode", "value"),
    [
        (
            "event.intercom_doorbell_picture",
            "doorbell_pic",
            base64.b64encode(b"https://some-picture-url.com/image.jpg"),
        ),
        (
            "event.intercom_doorbell_message",
            "alarm_message",
            base64.b64encode(b'{"some": "json", "random": "data"}'),
        ),
    ],
)
async def test_alarm_message_event(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    snapshot: SnapshotAssertion,
    entity_id: str,
    dpcode: str,
    value: str,
) -> None:
    """Test alarm message event."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    mock_device.status[dpcode] = value

    await notification_helper.async_send_device_update(mock_device, mock_device.status)

    # Verify event was triggered with correct type and decoded URL
    state = hass.states.get(entity_id)
    assert state.attributes == snapshot
    assert state.attributes["message"]


@pytest.mark.parametrize(
    "mock_device_code",
    ["wxkg_l8yaz4um5b3pwyvf"],
)
@pytest.mark.freeze_time("2024-01-01")
async def test_selective_state_update(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure event is only triggered when device reports actual data."""
    entity_id = "event.bathroom_smart_switch_button_1"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    # Initial state is unknown
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    # Device receives a data update - event gets triggered and state gets updated
    freezer.tick(10)
    await notification_helper.async_send_device_update(
        mock_device, {"switch_mode1": "click"}
    )
    assert hass.states.get(entity_id).state == "2024-01-01T00:00:10.000+00:00"

    # Device goes offline
    freezer.tick(10)
    await notification_helper.async_mock_offline(mock_device)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # Device comes back online - state should go back to last known value,
    # not new datetime since no new data update has come in
    freezer.tick(10)
    await notification_helper.async_mock_online(mock_device)
    assert hass.states.get(entity_id).state == "2024-01-01T00:00:10.000+00:00"

    # Device receives a new data update - event gets triggered and state gets updated
    freezer.tick(10)
    await notification_helper.async_send_device_update(
        mock_device, {"switch_mode1": "click"}
    )
    assert hass.states.get(entity_id).state == "2024-01-01T00:00:40.000+00:00"

    # Device receives a data update on a different datapoint - event doesn't
    # get triggered and state doesn't get updated
    freezer.tick(10)
    await notification_helper.async_send_device_update(
        mock_device, {"switch_mode2": "click"}
    )
    assert hass.states.get(entity_id).state == "2024-01-01T00:00:40.000+00:00"


@pytest.mark.parametrize(
    "mock_device_code",
    ["wxkg_l8yaz4um5b3pwyvf"],
)
@pytest.mark.freeze_time("2024-01-01")
async def test_switch1_value_event(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test wxkg devices that report button 1 via switch1_value."""
    mock_device.status.pop("switch_mode1", None)
    mock_device.status_range.pop("switch_mode1", None)
    mock_device.status["switch1_value"] = "single_click"
    mock_device.status_range["switch1_value"] = DeviceStatusRange(
        code="switch1_value",
        report_type=None,
        type="Enum",
        values=json_dumps({"range": ["single_click", "double_click", "long_press"]}),
    )

    entity_id = "event.bathroom_smart_switch_button_1"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes["event_types"] == [
        "single_click",
        "double_click",
        "long_press",
    ]

    freezer.tick(10)
    await notification_helper.async_send_device_update(
        mock_device, {"switch1_value": "single_click"}
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T00:00:10.000+00:00"
    assert state.attributes["event_type"] == "single_click"
