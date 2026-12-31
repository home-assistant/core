"""Tests for Daikin climate commands."""

from typing import Any

from aiohttp import ServerDisconnectedError
import probatio
from pydaikin.exceptions import DaikinException
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    HVACMode,
)
from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import CONF_HOST, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import ZoneDevice


async def _async_setup(hass: HomeAssistant, zone_device: ZoneDevice) -> None:
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ServerDisconnectedError(), "Server disconnected"),
        (DaikinException("rejected"), "rejected"),
        (TimeoutError(), "TimeoutError"),
    ],
)
async def test_set_hvac_mode_raises_a_clear_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    error: Exception,
    message: str,
) -> None:
    """A command the device doesn't take raises a translated error, not a crash."""
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None
    zone_device.set.side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: entity_id, "hvac_mode": HVACMode.HEAT},
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "error_communicating"
    assert err.value.translation_placeholders == {"error": message}


@pytest.mark.parametrize(
    ("service", "data", "settings"),
    [
        (ClimateService.SET_TEMPERATURE, {"temperature": 21.5}, {"stemp": "21.5"}),
        (ClimateService.SET_FAN_MODE, {"fan_mode": "Silence"}, {"f_rate": "silence"}),
        (
            ClimateService.SET_SWING_MODE,
            {"swing_mode": "Vertical"},
            {"f_dir": "vertical"},
        ),
    ],
)
async def test_climate_action_is_sent_to_the_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    service: str,
    data: dict[str, Any],
    settings: dict[str, str],
) -> None:
    """A valid temperature, fan mode or swing mode is sent to the device."""
    zone_device.support_fan_rate = True
    zone_device.support_swing_mode = True
    zone_device.fan_rate = ["Auto", "Silence"]
    zone_device.swing_modes = ["Off", "Vertical"]
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **data},
        blocking=True,
    )

    zone_device.set.assert_awaited_once_with(settings)


@pytest.mark.parametrize(
    ("service", "data", "error"),
    [
        (ClimateService.SET_TEMPERATURE, {"temperature": "warm"}, probatio.Invalid),
        (ClimateService.SET_TEMPERATURE, {"temperature": 99}, ServiceValidationError),
        (ClimateService.SET_FAN_MODE, {"fan_mode": "Warp"}, ServiceValidationError),
        (
            ClimateService.SET_SWING_MODE,
            {"swing_mode": "Sideways"},
            ServiceValidationError,
        ),
    ],
)
async def test_invalid_climate_value_is_rejected_before_the_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    service: str,
    data: dict[str, Any],
    error: type[Exception],
) -> None:
    """Home Assistant rejects a value that is no number or not offered."""
    zone_device.support_fan_rate = True
    zone_device.support_swing_mode = True
    zone_device.fan_rate = ["Auto", "Silence"]
    zone_device.swing_modes = ["Off", "Vertical"]
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None

    with pytest.raises(error):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **data},
            blocking=True,
        )

    zone_device.set.assert_not_awaited()


async def test_switch_command_raises_a_clear_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
) -> None:
    """Switches report a failed command the same way."""
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{zone_device.mac}-zone0"
    )
    assert entity_id is not None
    zone_device.set_zone.side_effect = ServerDisconnectedError()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert err.value.translation_key == "error_communicating"
