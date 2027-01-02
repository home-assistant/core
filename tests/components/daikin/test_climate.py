"""Tests for the Daikin climate entity."""

from datetime import timedelta
from typing import Any

from aiohttp import ServerDisconnectedError
from freezegun.api import FrozenDateTimeFactory
from pydaikin.exceptions import DaikinException
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.daikin.const import DOMAIN, KEY_MAC, TIMEOUT_SEC
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import CONF_HOST, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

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


@pytest.mark.parametrize("step", [0.5, 1.0])
async def test_target_temperature_step(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    step: float,
) -> None:
    """The climate entity exposes the step pydaikin reports."""
    zone_device.target_temperature_step = step
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None

    assert (
        hass.states.get(entity_id).attributes[
            ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP
        ]
        == step
    )


async def test_target_temperature_step_follows_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A step pydaikin changes shows up after the next refresh."""
    zone_device.target_temperature_step = 0.5
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None

    zone_device.target_temperature_step = 1.0
    freezer.tick(timedelta(seconds=TIMEOUT_SEC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get(entity_id).attributes[
            ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP
        ]
        == 1.0
    )


@pytest.mark.parametrize(
    ("unit_system", "step"),
    [(METRIC_SYSTEM, 0.5), (US_CUSTOMARY_SYSTEM, 1.0)],
)
async def test_one_step_down_changes_the_setpoint(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    unit_system: UnitSystem,
    step: float,
) -> None:
    """One exposed step below the shown setpoint is a new setpoint for the device."""
    hass.config.units = unit_system
    zone_device.target_temperature_step = 0.5
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None
    attributes = hass.states.get(entity_id).attributes
    assert attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == step

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: (
                attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] - step
            ),
        },
        blocking=True,
    )

    zone_device.set.assert_awaited_once_with({"stemp": "21.5"})


@pytest.mark.parametrize(
    ("service", "data", "payload"),
    [
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            {"mode": "hot"},
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: "Silence"},
            {"f_rate": "silence"},
        ),
        (
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: "Vertical"},
            {"f_dir": "vertical"},
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 23},
            {"stemp": "23"},
        ),
        (ClimateService.TURN_OFF, {}, {"mode": "off"}),
    ],
)
async def test_climate_command_payload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    service: str,
    data: dict[str, Any],
    payload: dict[str, str],
) -> None:
    """Each service argument reaches the device under its Daikin key."""
    zone_device.support_fan_rate = True
    zone_device.fan_rate = ["Auto", "Silence"]
    zone_device.support_swing_mode = True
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

    zone_device.set.assert_awaited_once_with(payload)
