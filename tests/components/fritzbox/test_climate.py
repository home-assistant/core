"""Tests for AVM Fritz!Box climate component."""

from datetime import timedelta
import re
from unittest.mock import Mock, _Call, call, patch

from freezegun.api import FrozenDateTimeFactory
from probatio import MultipleInvalid
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from requests.exceptions import HTTPError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.fritzbox.climate import (
    OFF_API_TEMPERATURE,
    ON_API_TEMPERATURE,
    PRESET_HOLIDAY,
    PRESET_SUMMER,
)
from homeassistant.components.fritzbox.const import DOMAIN
from homeassistant.components.fritzbox.services import (
    FritzboxService,
    FritzboxServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICES, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import (
    FritzDeviceClimateMock,
    FritzDeviceClimateWithoutTempSensorMock,
    set_devices,
    setup_config_entry,
)
from .const import CONF_FAKE_NAME, MOCK_CONFIG

ENTITY_ID = f"{CLIMATE_DOMAIN}.{CONF_FAKE_NAME}"


async def test_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    fritz: Mock,
) -> None:
    """Test setup of platform."""
    device = FritzDeviceClimateMock()
    with patch("homeassistant.components.fritzbox.PLATFORMS", [Platform.CLIMATE]):
        entry = await setup_config_entry(
            hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
        )

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_hkr_wo_temperature_sensor(hass: HomeAssistant, fritz: Mock) -> None:
    """Test hkr without exposing dedicated temperature sensor data block."""
    device = FritzDeviceClimateWithoutTempSensorMock()
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 18.0


async def test_target_temperature_on(hass: HomeAssistant, fritz: Mock) -> None:
    """Test turn device on."""
    device = FritzDeviceClimateMock()
    device.target_temperature = 127.0
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None


async def test_target_temperature_off(hass: HomeAssistant, fritz: Mock) -> None:
    """Test turn device on."""
    device = FritzDeviceClimateMock()
    device.target_temperature = 126.5
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None


async def test_update(hass: HomeAssistant, fritz: Mock) -> None:
    """Test update without error."""
    device = FritzDeviceClimateMock()
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 18
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 28
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 8
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 19.5

    device.temperature = 19
    device.target_temperature = 20

    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)

    assert fritz().update_devices.call_count == 2
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 19
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20


async def test_automatic_offset(hass: HomeAssistant, fritz: Mock) -> None:
    """Test when automatic offset is configured on fritz!box device."""
    device = FritzDeviceClimateMock()
    device.temperature = 18
    device.actual_temperature = 19
    device.target_temperature = 20
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 18
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 28
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 8
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20


async def test_update_error(hass: HomeAssistant, fritz: Mock) -> None:
    """Test update with error."""
    device = FritzDeviceClimateMock()
    fritz().update_devices.side_effect = ["", HTTPError("Boom"), ""]
    entry = await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )
    assert entry.state is ConfigEntryState.LOADED

    assert fritz().update_devices.call_count == 1
    assert fritz().login.call_count == 1

    next_update = dt_util.utcnow() + timedelta(seconds=35)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert fritz().update_devices.call_count == 3
    assert fritz().login.call_count == 2


@pytest.mark.parametrize(
    (
        "service_data",
        "expected_set_target_temperature_call_args",
        "expected_set_hkr_state_call_args",
    ),
    [
        ({ClimateServiceArgument.TEMPERATURE: 23}, [call(23, True)], []),
        (
            {
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
                ClimateServiceArgument.TEMPERATURE: 23,
            },
            [],
            [call("off", True)],
        ),
        (
            {
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
                ClimateServiceArgument.TEMPERATURE: 23,
            },
            [call(23, True)],
            [],
        ),
    ],
)
async def test_set_temperature(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: dict,
    expected_set_target_temperature_call_args: list[_Call],
    expected_set_hkr_state_call_args: list[_Call],
) -> None:
    """Test setting temperature."""
    device = FritzDeviceClimateMock()
    device.lock = False

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        True,
    )
    assert device.set_target_temperature.call_count == len(
        expected_set_target_temperature_call_args
    )
    assert (
        device.set_target_temperature.call_args_list
        == expected_set_target_temperature_call_args
    )
    assert device.set_hkr_state.call_count == len(expected_set_hkr_state_call_args)
    assert device.set_hkr_state.call_args_list == expected_set_hkr_state_call_args


@pytest.mark.parametrize(
    (
        "service_data",
        "target_temperature",
        "current_preset",
        "expected_set_target_temperature_call_args",
        "expected_set_hkr_state_call_args",
    ),
    [
        # mode off always sets hkr state off
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            22,
            PRESET_COMFORT,
            [],
            [call("off", True)],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            16,
            PRESET_ECO,
            [],
            [call("off", True)],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            16,
            None,
            [],
            [call("off", True)],
        ),
        # mode heat sets target temperature based on current scheduled preset,
        # when not already in mode heat
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            OFF_API_TEMPERATURE,
            PRESET_COMFORT,
            [call(22, True)],
            [],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            OFF_API_TEMPERATURE,
            PRESET_ECO,
            [call(16, True)],
            [],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            OFF_API_TEMPERATURE,
            None,
            [call(22, True)],
            [],
        ),
        # mode heat does not set target temperature, when already in mode heat
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, PRESET_COMFORT, [], []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, PRESET_ECO, [], []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, None, [], []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, PRESET_COMFORT, [], []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, PRESET_ECO, [], []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, None, [], []),
    ],
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: dict,
    target_temperature: float,
    current_preset: str,
    expected_set_target_temperature_call_args: list[_Call],
    expected_set_hkr_state_call_args: list[_Call],
) -> None:
    """Test setting hvac mode."""
    device = FritzDeviceClimateMock()

    device.lock = False
    device.target_temperature = target_temperature

    if current_preset is PRESET_COMFORT:
        device.nextchange_temperature = device.eco_temperature
    elif current_preset is PRESET_ECO:
        device.nextchange_temperature = device.comfort_temperature
    else:
        device.nextchange_endperiod = 0

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        True,
    )

    assert device.set_target_temperature.call_count == len(
        expected_set_target_temperature_call_args
    )
    assert (
        device.set_target_temperature.call_args_list
        == expected_set_target_temperature_call_args
    )
    assert device.set_hkr_state.call_count == len(expected_set_hkr_state_call_args)
    assert device.set_hkr_state.call_args_list == expected_set_hkr_state_call_args


@pytest.mark.parametrize(
    ("comfort_temperature", "expected_call_args"),
    [
        (20, [call("comfort", True)]),
        (28, [call("comfort", True)]),
        (ON_API_TEMPERATURE, [call("comfort", True)]),
    ],
)
async def test_set_preset_mode_comfort(
    hass: HomeAssistant,
    fritz: Mock,
    comfort_temperature: int,
    expected_call_args: list[_Call],
) -> None:
    """Test setting preset mode."""
    device = FritzDeviceClimateMock()

    device.lock = False
    device.comfort_temperature = comfort_temperature
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_COMFORT,
        },
        True,
    )
    assert device.set_hkr_state.call_count == len(expected_call_args)
    assert device.set_hkr_state.call_args_list == expected_call_args


@pytest.mark.parametrize(
    ("eco_temperature", "expected_call_args"),
    [
        (20, [call("eco", True)]),
        (16, [call("eco", True)]),
        (OFF_API_TEMPERATURE, [call("eco", True)]),
    ],
)
async def test_set_preset_mode_eco(
    hass: HomeAssistant,
    fritz: Mock,
    eco_temperature: int,
    expected_call_args: list[_Call],
) -> None:
    """Test setting preset mode."""
    device = FritzDeviceClimateMock()

    device.lock = False
    device.eco_temperature = eco_temperature
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_ECO,
        },
        True,
    )
    assert device.set_hkr_state.call_count == len(expected_call_args)
    assert device.set_hkr_state.call_args_list == expected_call_args


async def test_set_preset_mode_boost(
    hass: HomeAssistant,
    fritz: Mock,
) -> None:
    """Test setting preset mode."""
    device = FritzDeviceClimateMock()
    device.lock = False

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_BOOST,
        },
        True,
    )
    assert device.set_hkr_state.call_count == 1
    assert device.set_hkr_state.call_args_list == [call("on", True)]


async def test_preset_mode_update(hass: HomeAssistant, fritz: Mock) -> None:
    """Test preset mode."""
    device = FritzDeviceClimateMock()
    device.comfort_temperature = 23
    device.eco_temperature = 20
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] is None

    # test comfort preset
    device.target_temperature = 23
    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)

    assert fritz().update_devices.call_count == 2
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_COMFORT

    # test eco preset
    device.target_temperature = 20
    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)

    assert fritz().update_devices.call_count == 3
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_ECO

    # test boost preset by special temp
    device.target_temperature = 127  # special temp from the api
    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)

    assert fritz().update_devices.call_count == 4
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_BOOST

    # test boost preset by boost_active
    device.target_temperature = 21
    device.boost_active = True
    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)

    assert fritz().update_devices.call_count == 5
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_BOOST


async def test_discover_new_device(hass: HomeAssistant, fritz: Mock) -> None:
    """Test adding new discovered devices during runtime."""
    device = FritzDeviceClimateMock()
    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    state = hass.states.get(ENTITY_ID)
    assert state

    new_device = FritzDeviceClimateMock()
    new_device.ain = "7890 1234"
    new_device.name = "new_climate"
    set_devices(fritz, devices=[device, new_device])

    next_update = dt_util.utcnow() + timedelta(seconds=200)
    async_fire_time_changed(hass, next_update)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(f"{CLIMATE_DOMAIN}.new_climate")
    assert state


@pytest.mark.parametrize(
    "service_data",
    [
        {ClimateServiceArgument.TEMPERATURE: 23},
        {
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
    ],
)
async def test_set_temperature_lock(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: dict,
) -> None:
    """Test setting temperature  while device is locked."""
    device = FritzDeviceClimateMock()

    device.lock = True
    assert await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while manual access for"
            " telephone, app, or user interface is disabled"
            " on the device"
        ),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            True,
        )


@pytest.mark.parametrize(
    ("service_data", "target_temperature", "current_preset", "expected_call_args"),
    [
        # mode off always sets target temperature to 0
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            22,
            PRESET_COMFORT,
            [call(0, True)],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            16,
            PRESET_ECO,
            [call(0, True)],
        ),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.OFF}, 16, None, [call(0, True)]),
        # mode heat sets target temperature based on current scheduled preset,
        # when not already in mode heat
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            0.0,
            PRESET_COMFORT,
            [call(22, True)],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            0.0,
            PRESET_ECO,
            [call(16, True)],
        ),
        (
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            0.0,
            None,
            [call(22, True)],
        ),
        # mode heat does not set target temperature, when already in mode heat
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, PRESET_COMFORT, []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, PRESET_ECO, []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 16, None, []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, PRESET_COMFORT, []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, PRESET_ECO, []),
        ({ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}, 22, None, []),
    ],
)
async def test_set_hvac_mode_lock(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: dict,
    target_temperature: float,
    current_preset: str,
    expected_call_args: list[_Call],
) -> None:
    """Test setting hvac mode while device is locked."""
    device = FritzDeviceClimateMock()

    device.lock = True
    device.target_temperature = target_temperature

    if current_preset is PRESET_COMFORT:
        device.nextchange_temperature = device.eco_temperature
    elif current_preset is PRESET_ECO:
        device.nextchange_temperature = device.comfort_temperature
    else:
        device.nextchange_endperiod = 0

    assert await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while manual access for"
            " telephone, app, or user interface is disabled"
            " on the device"
        ),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            True,
        )


async def test_holidy_summer_mode(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, fritz: Mock
) -> None:
    """Test holiday and summer mode."""
    device = FritzDeviceClimateMock()
    device.lock = False

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    # initial state
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.HEAT,
        HVACMode.OFF,
    ]
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] is None
    assert state.attributes[ClimateEntityCapabilityAttribute.PRESET_MODES] == [
        PRESET_ECO,
        PRESET_COMFORT,
        PRESET_BOOST,
    ]

    # test holiday mode
    device.holiday_active = True
    device.summer_active = False
    freezer.tick(timedelta(seconds=200))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.HEAT,
        HVACMode.OFF,
    ]
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_HOLIDAY
    assert state.attributes[ClimateEntityCapabilityAttribute.PRESET_MODES] == [
        PRESET_HOLIDAY
    ]

    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while holiday or summer mode is active on the device"
        ),
    ):
        await hass.services.async_call(
            "climate",
            ClimateService.SET_HVAC_MODE,
            {"entity_id": ENTITY_ID, ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            blocking=True,
        )
    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while holiday or summer mode is active on the device"
        ),
    ):
        await hass.services.async_call(
            "climate",
            ClimateService.SET_PRESET_MODE,
            {
                "entity_id": ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_HOLIDAY,
            },
            blocking=True,
        )

    # test summer mode
    device.holiday_active = False
    device.summer_active = True
    freezer.tick(timedelta(seconds=200))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.HEAT,
        HVACMode.OFF,
    ]
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_SUMMER
    assert state.attributes[ClimateEntityCapabilityAttribute.PRESET_MODES] == [
        PRESET_SUMMER
    ]

    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while holiday or summer mode is active on the device"
        ),
    ):
        await hass.services.async_call(
            "climate",
            ClimateService.SET_HVAC_MODE,
            {"entity_id": ENTITY_ID, ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            blocking=True,
        )
    with pytest.raises(
        HomeAssistantError,
        match=(
            "Can't change settings while holiday or summer mode is active on the device"
        ),
    ):
        await hass.services.async_call(
            "climate",
            ClimateService.SET_PRESET_MODE,
            {"entity_id": ENTITY_ID, ClimateServiceArgument.PRESET_MODE: PRESET_SUMMER},
            blocking=True,
        )

    # back to normal state
    device.holiday_active = False
    device.summer_active = False
    freezer.tick(timedelta(seconds=200))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.HEAT,
        HVACMode.OFF,
    ]
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] is None
    assert state.attributes[ClimateEntityCapabilityAttribute.PRESET_MODES] == [
        PRESET_ECO,
        PRESET_COMFORT,
        PRESET_BOOST,
    ]


@pytest.mark.parametrize(
    "service_data",
    [
        {FritzboxServiceArgument.DURATION: 1},
        {FritzboxServiceArgument.DURATION: 30},
        {FritzboxServiceArgument.DURATION: 86400},
    ],
)
async def test_set_window_open_good(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: dict[str, int],
) -> None:
    """Test set_window_open action with valid durations."""
    device = FritzDeviceClimateMock()

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        DOMAIN,
        FritzboxService.SET_WINDOW_OPEN,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        True,
    )
    assert device.set_window_open.call_count == 1
    assert device.set_window_open.call_args.args == (
        service_data[FritzboxServiceArgument.DURATION],
        True,
    )


@pytest.mark.parametrize(
    "service_data",
    [
        (
            {FritzboxServiceArgument.DURATION: 0},
            re.escape("value must be at least 1 at 'duration'"),
        ),
        (
            {FritzboxServiceArgument.DURATION: 86401},
            re.escape("value must be at most 86400 at 'duration'"),
        ),
    ],
)
async def test_set_window_open_bad(
    hass: HomeAssistant,
    fritz: Mock,
    service_data: tuple[dict[str, int], str],
) -> None:
    """Test set_window_open action with invalid durations."""
    device = FritzDeviceClimateMock()

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    with pytest.raises(MultipleInvalid, match=service_data[1]):
        await hass.services.async_call(
            DOMAIN,
            FritzboxService.SET_WINDOW_OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data[0]},
            True,
        )

    assert device.set_window_open.call_count == 0


async def test_set_window_close(
    hass: HomeAssistant,
    fritz: Mock,
) -> None:
    """Test set_window_close action."""
    device = FritzDeviceClimateMock()

    await setup_config_entry(
        hass, MOCK_CONFIG[DOMAIN][CONF_DEVICES][0], ENTITY_ID, device, fritz
    )

    await hass.services.async_call(
        DOMAIN,
        FritzboxService.SET_WINDOW_CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )

    assert device.set_window_open.call_count == 1
    assert device.set_window_open.call_args.args == (
        0,
        True,
    )
