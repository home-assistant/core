"""Tests for the Honeywell Lyric climate platform."""

import asyncio
from collections.abc import Generator
from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, MagicMock, call, patch

from aiolyric.exceptions import LyricException
from aiolyric.objects.device import LyricDevice
from aiolyric.objects.location import LyricLocation
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_DIFFUSE,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.lyric.const import DOMAIN
from homeassistant.components.lyric.services import LyricService
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

LCC_ENTITY_ID = "climate.hallway_thermostat"
LCC_MAC_ID = "AABBCC000011"
TCC_ENTITY_ID = "climate.landing_thermostat"
TCC_MAC_ID = "AABBCC000012"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the climate platform."""
    with patch("homeassistant.components.lyric.PLATFORMS", [Platform.CLIMATE]):
        yield


@pytest.fixture
async def mock_lyric(
    hass: HomeAssistant,
    setup_credentials: None,
    mock_config_entry: MockConfigEntry,
    mock_lyric_thermostats: MagicMock,
) -> MagicMock:
    """Set up the integration and return the mocked Lyric client."""
    await setup_integration(hass, mock_config_entry)
    return mock_lyric_thermostats


def set_changeable_values(lyric: MagicMock, mac_id: str, **values: Any) -> None:
    """Change a thermostat's changeable values in the mocked API data."""
    device = lyric.locations[0].devices_dict[mac_id]
    device.attributes["changeableValues"].update(values)


@pytest.mark.usefixtures("mock_lyric")
async def test_climate(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the climate entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_hvac_action_idle(
    hass: HomeAssistant, mock_lyric: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the action is idle when the equipment is off but the mode is not."""
    lyric_device = mock_lyric.locations[0].devices_dict[LCC_MAC_ID]
    lyric_device.attributes["operationStatus"]["mode"] = "EquipmentOff"
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LCC_ENTITY_ID).attributes[
        ClimateEntityStateAttribute.HVAC_ACTION
    ] == (HVACAction.IDLE)


async def test_emergency_heat_mode(
    hass: HomeAssistant, mock_lyric: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test emergency heat shows as heat."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode="EmergencyHeat")
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(LCC_ENTITY_ID)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20


async def test_no_mode(
    hass: HomeAssistant, mock_lyric: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a thermostat that reports no mode is unknown."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode=None)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LCC_ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize("mode", ["Heat", "Cool", "Auto", "Off"])
async def test_min_max_temp_no_limits(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    freezer: FrozenDateTimeFactory,
    mode: str,
) -> None:
    """Test a thermostat that reports no limits gets the default range."""
    lyric_device = mock_lyric.locations[0].devices_dict[LCC_MAC_ID]
    for limit in (
        "minHeatSetpoint",
        "maxHeatSetpoint",
        "minCoolSetpoint",
        "maxCoolSetpoint",
    ):
        del lyric_device.attributes[limit]
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode=mode)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    attributes = hass.states.get(LCC_ENTITY_ID).attributes
    assert attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == DEFAULT_MIN_TEMP
    assert attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == DEFAULT_MAX_TEMP


@pytest.mark.parametrize(
    ("mode", "min_temp", "max_temp"),
    [
        pytest.param("Heat", 4.5, 32, id="heat"),
        pytest.param("EmergencyHeat", 4.5, 32, id="emergency_heat"),
        pytest.param("Cool", 10, 37, id="cool"),
        pytest.param("Auto", 4.5, 37, id="heat_cool"),
        pytest.param("Off", 4.5, 37, id="off"),
    ],
)
async def test_min_max_temp_follow_mode(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    freezer: FrozenDateTimeFactory,
    mode: str,
    min_temp: float,
    max_temp: float,
) -> None:
    """Test the setpoint range uses the limits of the current mode."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode=mode)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    attributes = hass.states.get(LCC_ENTITY_ID).attributes
    assert attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == min_temp
    assert attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == max_temp


@pytest.mark.parametrize("mode", ["Heat", "Cool"])
async def test_min_max_temp_auto_changeover(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    freezer: FrozenDateTimeFactory,
    mode: str,
) -> None:
    """Test the range spans heat and cool while auto changeover is active."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode=mode, autoChangeoverActive=True)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    attributes = hass.states.get(LCC_ENTITY_ID).attributes
    assert attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 4.5
    assert attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 37


@pytest.mark.parametrize(
    ("allowed_modes", "min_temp", "max_temp"),
    [
        pytest.param(["Heat", "Off"], 4.5, 32, id="heat_only"),
        pytest.param(["Cool", "Off"], 10, 37, id="cool_only"),
        pytest.param(["Off"], 4.5, 32, id="no_heat_or_cool"),
    ],
)
async def test_min_max_temp_allowed_modes(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    freezer: FrozenDateTimeFactory,
    allowed_modes: list[str],
    min_temp: float,
    max_temp: float,
) -> None:
    """Test the range only uses the limits of the modes the device allows."""
    lyric_device = mock_lyric.locations[0].devices_dict[LCC_MAC_ID]
    lyric_device.attributes["allowedModes"] = allowed_modes
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode="Off")
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    attributes = hass.states.get(LCC_ENTITY_ID).attributes
    assert attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == min_temp
    assert attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == max_temp


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param("Heat", {"heat_setpoint": 21}, id="heat"),
        pytest.param("EmergencyHeat", {"heat_setpoint": 21}, id="emergency_heat"),
        pytest.param("Cool", {"cool_setpoint": 21}, id="cool"),
    ],
)
async def test_set_temperature(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    mode: str,
    expected: dict[str, Any],
) -> None:
    """Test setting the target temperature."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode=mode)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: LCC_ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 21},
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(ANY, ANY, **expected)


@pytest.mark.parametrize(
    ("entity_id", "mac_id", "expected"),
    [
        pytest.param(
            LCC_ENTITY_ID,
            LCC_MAC_ID,
            {"heat_setpoint": 20, "cool_setpoint": 25, "mode": None},
            id="lcc",
        ),
        pytest.param(
            TCC_ENTITY_ID,
            TCC_MAC_ID,
            {"heat_setpoint": 68, "cool_setpoint": 77, "mode": "Heat"},
            id="tcc",
        ),
    ],
)
async def test_set_temperature_range(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    entity_id: str,
    mac_id: str,
    expected: dict[str, Any],
) -> None:
    """Test setting the target temperature range in auto mode."""
    set_changeable_values(mock_lyric, mac_id, mode="Auto", autoChangeoverActive=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 25,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(ANY, ANY, **expected)


async def test_set_temperature_range_missing(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test auto mode needs both ends of the temperature range."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode="Auto")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: LCC_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 21,
            },
            blocking=True,
        )

    mock_lyric.update_thermostat.assert_not_awaited()


async def test_set_temperature_off(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test setting the temperature does nothing while the thermostat is off."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: TCC_ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 21},
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_not_awaited()


def store_mode_changes(lyric: MagicMock, mac_id: str) -> None:
    """Store a changed mode in the mocked API data once the request is done."""

    async def update_thermostat(*args: Any, mode: str | None = None, **_: Any) -> None:
        await asyncio.sleep(0)
        if mode is not None:
            set_changeable_values(lyric, mac_id, mode=mode)

    lyric.update_thermostat.side_effect = update_thermostat


@pytest.mark.parametrize(
    ("entity_id", "mac_id", "auto_changeover", "setpoint"),
    [
        pytest.param(LCC_ENTITY_ID, LCC_MAC_ID, None, 25, id="lcc_from_heat"),
        pytest.param(TCC_ENTITY_ID, TCC_MAC_ID, False, 77, id="tcc_from_off"),
    ],
)
async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    entity_id: str,
    mac_id: str,
    auto_changeover: bool | None,
    setpoint: float,
) -> None:
    """Test the mode is changed first and the temperature goes to its setpoint."""
    store_mode_changes(mock_lyric, mac_id)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, mode="Cool", auto_changeover_active=auto_changeover),
        call(ANY, ANY, cool_setpoint=setpoint),
    ]


async def test_set_temperature_with_unsupported_hvac_mode(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test a mode the thermostat does not have is refused before anything is sent."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: LCC_ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    assert err.value.translation_key == "not_valid_hvac_mode"
    mock_lyric.update_thermostat.assert_not_awaited()


async def test_set_temperature_with_hvac_mode_old_mode_read(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test the temperature goes to the new mode's setpoint if a read has the old mode."""
    store_mode_changes(mock_lyric, LCC_MAC_ID)

    async def get_locations() -> None:
        set_changeable_values(mock_lyric, LCC_MAC_ID, mode="Heat")

    mock_lyric.get_locations.side_effect = get_locations

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, mode="Cool", auto_changeover_active=None),
        call(ANY, ANY, cool_setpoint=25),
    ]


async def test_set_temperature_with_hvac_mode_left_out_of_read(
    hass: HomeAssistant, mock_lyric: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the new mode's setpoint is used if a read leaves the thermostat out."""
    # A read since setup, so the thermostat isn't the one from setup anymore
    location = LyricLocation(MagicMock(), deepcopy(mock_lyric.locations[0].attributes))
    mock_lyric.locations = [location]
    mock_lyric.locations_dict = {location.location_id: location}
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    async def update_thermostat(
        _: LyricLocation, device: LyricDevice, **__: Any
    ) -> None:
        device.attributes["changeableValues"]["mode"] = "Cool"
        mock_lyric.locations_dict = {}

    mock_lyric.update_thermostat.side_effect = update_thermostat

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, mode="Cool", auto_changeover_active=None),
        call(ANY, ANY, cool_setpoint=25),
    ]


@pytest.mark.parametrize("mode", ["Heat", "Cool"])
async def test_set_temperature_range_with_hvac_mode_tcc(
    hass: HomeAssistant, mock_lyric: MagicMock, mode: str
) -> None:
    """Test the range is set and the mode kept when auto is turned on with it."""
    set_changeable_values(mock_lyric, TCC_MAC_ID, mode=mode)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: TCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 25,
        },
        blocking=True,
    )

    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, auto_changeover_active=True),
        call(ANY, ANY, cool_setpoint=77, heat_setpoint=68, mode=None),
    ]


async def test_set_temperature_during_hvac_mode_change(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test a temperature set during a mode change goes to the new mode's setpoint."""
    store_mode_changes(mock_lyric, LCC_MAC_ID)

    await asyncio.gather(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: LCC_ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        ),
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: LCC_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        ),
    )

    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, mode="Cool", auto_changeover_active=None),
        call(ANY, ANY, cool_setpoint=25),
    ]


@pytest.mark.parametrize(
    ("hvac_mode", "expected"),
    [
        pytest.param(
            HVACMode.COOL,
            {"mode": "Cool", "auto_changeover_active": None},
            id="cool",
        ),
        pytest.param(
            HVACMode.HEAT_COOL,
            {"mode": "Auto", "auto_changeover_active": True},
            id="heat_cool",
        ),
    ],
)
async def test_set_hvac_mode_lcc(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    hvac_mode: HVACMode,
    expected: dict[str, Any],
) -> None:
    """Test setting the HVAC mode on an LCC thermostat."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(ANY, ANY, **expected)


async def test_set_hvac_mode_heat_keeps_emergency_heat(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test setting heat while in emergency heat leaves emergency heat on."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode="EmergencyHeat")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_not_awaited()
    # Only the read at setup
    mock_lyric.get_locations.assert_awaited_once()


async def test_set_temperature_with_heat_keeps_emergency_heat(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test setting heat with a temperature leaves emergency heat on."""
    set_changeable_values(mock_lyric, LCC_MAC_ID, mode="EmergencyHeat")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            ClimateServiceArgument.TEMPERATURE: 21,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(ANY, ANY, heat_setpoint=21)


async def test_set_hvac_mode_tcc(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test setting the HVAC mode on a TCC thermostat."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: TCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(
        ANY, ANY, mode="Cool", auto_changeover_active=False
    )


async def test_set_hvac_mode_tcc_heat_cool(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test switching a TCC thermostat to auto while it is already running."""
    set_changeable_values(mock_lyric, TCC_MAC_ID, mode="Heat")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: TCC_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(
        ANY, ANY, auto_changeover_active=True
    )


async def test_set_hvac_mode_tcc_heat_cool_from_off(
    hass: HomeAssistant, mock_lyric: MagicMock
) -> None:
    """Test a TCC thermostat that is off is switched to heat before auto."""
    with patch("homeassistant.components.lyric.climate.asyncio.sleep") as mock_sleep:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: TCC_ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
            },
            blocking=True,
        )

    mock_sleep.assert_awaited_once_with(3)
    assert mock_lyric.update_thermostat.await_args_list == [
        call(ANY, ANY, mode="Heat", auto_changeover_active=False),
        call(ANY, ANY, mode="Heat", auto_changeover_active=True),
    ]


async def test_set_preset_mode(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test setting the preset mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: "PermanentHold",
        },
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(
        ANY, ANY, thermostat_setpoint_status="PermanentHold"
    )


async def test_set_fan_mode(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test setting the fan mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: LCC_ENTITY_ID,
            ClimateServiceArgument.FAN_MODE: FAN_DIFFUSE,
        },
        blocking=True,
    )

    mock_lyric.update_fan.assert_awaited_once_with(ANY, ANY, mode="Circulate")


async def test_set_hold_time(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test the set hold time action."""
    await hass.services.async_call(
        DOMAIN,
        LyricService.SET_HOLD_TIME,
        {TargetKey.ENTITY_ID: LCC_ENTITY_ID, "time_period": "01:00:00"},
        blocking=True,
    )

    mock_lyric.update_thermostat.assert_awaited_once_with(
        ANY, ANY, thermostat_setpoint_status="HoldUntil", next_period_time=ANY
    )


@pytest.mark.parametrize(
    ("domain", "service", "data", "translation_key"),
    [
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 21},
            "failed_to_set_temperature",
            id="temperature",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            "failed_to_set_temperature",
            id="temperature_with_hvac_mode",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            "failed_to_set_hvac_mode",
            id="hvac_mode",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "PermanentHold"},
            "failed_to_set_preset_mode",
            id="preset_mode",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_DIFFUSE},
            "failed_to_set_fan_mode",
            id="fan_mode",
        ),
        pytest.param(
            DOMAIN,
            LyricService.SET_HOLD_TIME,
            {"time_period": "01:00:00"},
            "failed_to_set_hold_time",
            id="hold_time",
        ),
    ],
)
async def test_action_error(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    domain: str,
    service: str,
    data: dict[str, Any],
    translation_key: str,
) -> None:
    """Test API errors are raised as translated errors and data is still refreshed."""
    mock_lyric.update_thermostat.side_effect = LyricException("error")
    mock_lyric.update_fan.side_effect = LyricException("error")
    mock_lyric.get_locations.reset_mock()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            domain,
            service,
            {TargetKey.ENTITY_ID: LCC_ENTITY_ID, **data},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    assert (
        mock_lyric.update_thermostat.await_count + mock_lyric.update_fan.await_count
        == 1
    )
    mock_lyric.get_locations.assert_awaited_once()
