"""Tests for YoLink valve actions."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import (
    ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER,
    ATTR_DEVICE_SPRINKLER,
    ATTR_DEVICE_SPRINKLER_V2,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN, ValveService
from homeassistant.components.yolink.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import setup_device

DEVICE_VALVE_ENTITY = "valve.device_valve"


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


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("action", "running", "expected_state"),
    [
        pytest.param(ValveService.OPEN, True, "open", id="open"),
        pytest.param(ValveService.CLOSE, False, "closed", id="close"),
    ],
)
async def test_sprinkler_v2_valve(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: ValveService,
    running: bool,
    expected_state: str,
) -> None:
    """Operate a second-generation sprinkler valve."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER_V2,
        {"state": {"running": False}},
    )
    await hass.services.async_call(
        VALVE_DOMAIN,
        action,
        target={TargetKey.ENTITY_ID: DEVICE_VALVE_ENTITY},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SprinklerV2.setState"
    assert request["params"] == {"running": running}
    assert hass.states.get(DEVICE_VALVE_ENTITY).state == expected_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_sprinkler_missing_mode_and_recovery(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Mark the sprinkler unavailable without its mode and restore it on a report."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER,
        {"state": {"mode": "manual", "watering": {"left": 1, "total": 1}}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"valve": True})
    await hass.async_block_till_done()
    assert hass.states.get(DEVICE_VALVE_ENTITY).state == "unavailable"
    listener.on_message(device, {"valve": True, "state": {"mode": "manual"}})
    await hass.async_block_till_done()
    assert hass.states.get(DEVICE_VALVE_ENTITY).state == "open"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_water_meter_valve_not_operable_in_mode_a(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Reject valve commands when a water meter is in network mode A."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {"state": {"valve": "closed"}, "loraInfo": {"devNetType": "A"}},
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="meter",
            name="Meter",
            token="token",
            type="WaterMeterController",
            modelName="YS5009-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client.execute.reset_mock()
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            VALVE_DOMAIN,
            ValveService.OPEN,
            target={TargetKey.ENTITY_ID: "valve.meter_valve_state"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "valve_inoperable_currently"
    client.execute.assert_not_awaited()
