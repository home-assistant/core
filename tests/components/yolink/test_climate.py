"""Tests for YoLink climate."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import setup_device

THERMOSTAT_ENTITY_ID = "climate.thermostat"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("action", "parameters", "method", "expected"),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: "cool"},
            "Thermostat.setState",
            [{"mode": "cool"}],
            id="mode",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TARGET_TEMP_LOW: 18,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 24,
            },
            "Thermostat.setState",
            [{"lowTemp": 18}, {"highTemp": 24}],
            id="temperature",
        ),
        pytest.param(
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "eco"},
            "Thermostat.setECO",
            [{"mode": "on"}],
            id="preset",
        ),
    ],
)
async def test_thermostat_actions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: ClimateService,
    parameters: dict[str, Any],
    method: str,
    expected: list[dict[str, Any]],
) -> None:
    """Test thermostat action requests through HA services."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "Thermostat",
        {
            "state": {"mode": "heat", "temperature": 20, "fan": "auto"},
            "eco": {"mode": "on"},
        },
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        action,
        parameters,
        target={TargetKey.ENTITY_ID: "climate.device"},
        blocking=True,
    )
    requests = [call.kwargs["bsdp"] for call in client.execute.await_args_list]
    assert [
        request["params"] for request in requests if request["method"] == method
    ] == expected


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_thermostat_report_and_fan_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test thermostat reports and fan control through Home Assistant."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {
                "state": {"mode": "heat", "temperature": 20, "fan": "auto"},
                "eco": {"mode": "on"},
            },
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="thermostat", name="Thermostat", token="token", type="Thermostat"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (state := hass.states.get(THERMOSTAT_ENTITY_ID)) is not None
    assert state.state == "heat"
    assert state.attributes["current_temperature"] == 20

    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(
        device, {"state": {"mode": "cool", "temperature": 23, "fan": "auto"}}
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(THERMOSTAT_ENTITY_ID)) is not None
    assert state.state == "cool"
    assert state.attributes["current_temperature"] == 23

    client.execute.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {ClimateServiceArgument.FAN_MODE: "on"},
        target={TargetKey.ENTITY_ID: THERMOSTAT_ENTITY_ID},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Thermostat.setState"
    assert (state := hass.states.get(THERMOSTAT_ENTITY_ID)) is not None
    assert state.attributes["fan_mode"] == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_thermostat_initial_report_without_eco(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Create a thermostat before its preset mode is reported."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {"state": {"mode": "heat", "temperature": 20, "fan": "auto"}},
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="thermostat", name="Thermostat", token="token", type="Thermostat"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(THERMOSTAT_ENTITY_ID)) is not None
    assert state.state == "heat"
    assert state.attributes["preset_mode"] is None
