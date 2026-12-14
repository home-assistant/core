"""Tests for YoLink valve actions."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER, ATTR_DEVICE_SPRINKLER
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN, ValveService
from homeassistant.components.yolink.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "entity_key", "device_state", "method", "params"),
    [
        pytest.param(
            ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER,
            "valve_2_state",
            {"state": {"valves": {"0": "close", "1": "close"}}},
            "WaterMeterMultiController.setState",
            {"valves": {"1": "open"}},
            id="multi-channel-water-meter",
        ),
        pytest.param(
            ATTR_DEVICE_SPRINKLER,
            "valve",
            {"state": {"mode": "manual", "watering": {"left": 1, "total": 1}}},
            "Sprinkler.setManualWater",
            {"state": "start"},
            id="sprinkler",
        ),
    ],
)
async def test_open_valve_sends_one_command(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    entity_key: str,
    device_state: dict[str, Any],
    method: str,
    params: dict[str, Any],
) -> None:
    """Test that HA sends a single device-specific command when opening a valve."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": device_state, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="valve-device",
            name="Valve Device",
            token="token",
            type=device_type,
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        VALVE_DOMAIN, DOMAIN, f"valve-device {entity_key}"
    )
    assert entity_id is not None
    client.execute.reset_mock()

    await hass.services.async_call(
        VALVE_DOMAIN,
        ValveService.OPEN,
        target={TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == method
    assert request["params"] == params


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_valve_offline(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test that an expired device report makes the valve unavailable."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {"state": {"mode": "manual", "watering": {"left": 1, "total": 1}}},
            "reportAt": (dt_util.utcnow() - timedelta(days=2)).isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="valve-device",
            name="Valve Device",
            token="token",
            type=ATTR_DEVICE_SPRINKLER,
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        VALVE_DOMAIN, DOMAIN, "valve-device valve"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
