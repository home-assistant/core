"""Tests for YoLink binary sensor."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import (
    ATTR_DEVICE_DOOR_SENSOR,
    ATTR_DEVICE_LEAK_SENSOR,
    ATTR_DEVICE_MOTION_SENSOR,
    ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
)

from homeassistant.core import HomeAssistant

from . import setup_device


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("report", "expected_state"),
    [
        pytest.param({"state": {"waterDetection": "leak"}}, "on", id="leak"),
        pytest.param(
            {"state": {"waterDetection": "normal"}, "waterDetectionMode": "WaterPeak"},
            "on",
            id="water-peak",
        ),
        pytest.param(
            {"state": {"waterDetection": "leak"}, "alarm": ["Alert.DetectorError"]},
            "unavailable",
            id="detector-error",
        ),
        pytest.param(
            {
                "state": {"waterDetection": "leak"},
                "alarmState": {"detectorError": True},
            },
            "unavailable",
            id="alarm-state-error",
        ),
    ],
)
async def test_leak_sensor_reports(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    report: dict[str, Any],
    expected_state: str,
) -> None:
    """Test water detection modes and detector errors."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
        {"state": {"waterDetection": "normal"}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, report)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.device_moisture").state == expected_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "initial", "report", "entity_id"),
    [
        pytest.param(
            ATTR_DEVICE_DOOR_SENSOR,
            "closed",
            "open",
            "binary_sensor.device_door",
            id="door",
        ),
        pytest.param(
            ATTR_DEVICE_MOTION_SENSOR,
            "normal",
            "alert",
            "binary_sensor.device_motion",
            id="motion",
        ),
        pytest.param(
            ATTR_DEVICE_LEAK_SENSOR,
            "normal",
            "alert",
            "binary_sensor.device_moisture",
            id="leak",
        ),
    ],
)
async def test_binary_sensor_report(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    initial: str,
    report: str,
    entity_id: str,
) -> None:
    """Update the binary sensor entity from a device report."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, device_type, {"state": initial}
    )
    assert hass.states.get(entity_id).state == "off"

    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": report})
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "on"
