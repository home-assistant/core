"""Tests for gree component."""

from datetime import timedelta
from unittest.mock import DEFAULT as DEFAULT_MOCK, AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from greeclimate.device import HorizontalSwing, TemperatureUnits, VerticalSwing
from greeclimate.exceptions import DeviceNotBoundError, DeviceTimeoutError
from greeclimate.network import Response
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_ECO,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.gree.climate import (
    FAN_MODES_INVERSE,
    HORIZONTAL_SWING_MODES_INVERSE,
    HVAC_MODES,
    HVAC_MODES_INVERSE,
    VERTICAL_SWING_MODES_INVERSE,
    GreeClimateEntity,
)
from homeassistant.components.gree.const import (
    DISCOVERY_SCAN_INTERVAL,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    MAX_EXPECTED_RESPONSE_TIME_INTERVAL,
    UPDATE_INTERVAL,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from .common import async_setup_gree, build_device_mock

ENTITY_ID = f"{CLIMATE_DOMAIN}.fake_device_1"


async def test_discovery_called_once(hass: HomeAssistant, discovery, device) -> None:
    """Test discovery is only ever called once."""
    await async_setup_gree(hass)
    assert discovery.call_count == 1

    await hass.async_block_till_done()
    assert discovery.call_count == 1


async def test_discovery_setup(hass: HomeAssistant, discovery, device) -> None:
    """Test setup of platform."""
    MockDevice1 = build_device_mock(
        name="fake-device-1", ipAddress="1.1.1.1", mac="aabbcc112233"
    )
    MockDevice2 = build_device_mock(
        name="fake-device-2", ipAddress="2.2.2.2", mac="bbccdd223344"
    )

    discovery.return_value.mock_devices = [MockDevice1, MockDevice2]
    device.side_effect = [MockDevice1, MockDevice2]

    await async_setup_gree(hass)
    await hass.async_block_till_done()
    assert discovery.call_count == 1
    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 2


async def test_discovery_setup_connection_error(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test gree integration is setup."""
    MockDevice1 = build_device_mock(
        name="fake-device-1", ipAddress="1.1.1.1", mac="aabbcc112233"
    )
    MockDevice1.bind = AsyncMock(side_effect=DeviceNotBoundError)
    MockDevice1.update_state = AsyncMock(side_effect=DeviceNotBoundError)

    discovery.return_value.mock_devices = [MockDevice1]
    device.return_value = MockDevice1

    await async_setup_gree(hass)
    await hass.async_block_till_done()

    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 1
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE


async def test_discovery_after_setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Test gree devices don't change after multiple discoveries."""
    MockDevice1 = build_device_mock(
        name="fake-device-1", ipAddress="1.1.1.1", mac="aabbcc112233"
    )
    MockDevice1.bind = AsyncMock(side_effect=DeviceNotBoundError)

    MockDevice2 = build_device_mock(
        name="fake-device-2", ipAddress="2.2.2.2", mac="bbccdd223344"
    )
    MockDevice2.bind = AsyncMock(side_effect=DeviceTimeoutError)

    discovery.return_value.mock_devices = [MockDevice1, MockDevice2]
    device.side_effect = [MockDevice1, MockDevice2]

    await async_setup_gree(hass)  # Update 1

    assert discovery.return_value.scan_count == 1
    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 2

    # rediscover the same devices shouldn't change anything
    discovery.return_value.mock_devices = [MockDevice1, MockDevice2]
    device.side_effect = [MockDevice1, MockDevice2]

    freezer.tick(timedelta(seconds=DISCOVERY_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert discovery.return_value.scan_count == 2
    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 2


async def test_discovery_add_device_after_setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Test gree devices can be added after initial setup."""
    MockDevice1 = build_device_mock(
        name="fake-device-1", ipAddress="1.1.1.1", mac="aabbcc112233"
    )
    MockDevice1.bind = AsyncMock(side_effect=DeviceNotBoundError)

    MockDevice2 = build_device_mock(
        name="fake-device-2", ipAddress="2.2.2.2", mac="bbccdd223344"
    )
    MockDevice2.bind = AsyncMock(side_effect=DeviceTimeoutError)

    discovery.return_value.mock_devices = [MockDevice1]
    device.side_effect = [MockDevice1]

    await async_setup_gree(hass)  # Update 1
    await hass.async_block_till_done()

    assert discovery.return_value.scan_count == 1
    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 1

    # rediscover the same devices shouldn't change anything
    discovery.return_value.mock_devices = [MockDevice2]
    device.side_effect = [MockDevice2]

    freezer.tick(timedelta(seconds=DISCOVERY_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert discovery.return_value.scan_count == 2
    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 2


async def test_discovery_device_bind_after_setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Test gree devices can be added after a late device bind."""
    MockDevice1 = build_device_mock(
        name="fake-device-1", ipAddress="1.1.1.1", mac="aabbcc112233"
    )
    MockDevice1.bind = AsyncMock(side_effect=DeviceNotBoundError)
    MockDevice1.update_state = AsyncMock(side_effect=DeviceNotBoundError)

    discovery.return_value.mock_devices = [MockDevice1]
    device.return_value = MockDevice1

    await async_setup_gree(hass)  # Update 1

    assert len(hass.states.async_all(CLIMATE_DOMAIN)) == 1
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE

    # Now the device becomes available
    MockDevice1.bind.side_effect = None
    MockDevice1.update_state.side_effect = None

    freezer.tick(timedelta(seconds=DISCOVERY_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state != STATE_UNAVAILABLE


async def test_update_connection_failure(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Testing update hvac connection failure exception."""
    device().update_state.side_effect = [
        DEFAULT_MOCK,
        DeviceTimeoutError,
        DeviceTimeoutError,
    ]

    await async_setup_gree(hass)  # Update 1

    async def run_update():
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
        async_fire_time_changed(hass)

    await hass.async_block_till_done()

    # Update 2
    await run_update()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE

    # Update 3
    await run_update()

    # Update 4
    await run_update()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE


async def test_update_connection_send_failure_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device: MagicMock,
) -> None:
    """Testing update hvac connection failure recovery."""
    fake_device = device()
    fake_device.update_state.side_effect = [
        DeviceTimeoutError,
        DeviceTimeoutError,
        DeviceTimeoutError,
    ]

    await async_setup_gree(hass)  # Update 1

    async def run_update() -> None:
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    await hass.async_block_till_done()

    await run_update()  # Update 2
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE

    await run_update()  # Update 3
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE

    fake_device.callbacks[Response.RESULT]({})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE


async def test_update_unhandled_exception(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Testing update hvac connection unhandled response exception."""
    device().update_state.side_effect = [DEFAULT_MOCK, Exception]

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE


async def test_send_command_device_timeout(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery, device
) -> None:
    """Test for sending power on command to the device with a device timeout."""
    await async_setup_gree(hass)

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE

    device().push_state_update.side_effect = DeviceTimeoutError

    # Send failure should not raise exceptions or change device state
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_unresponsive_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device: MagicMock,
) -> None:
    """Test for unresponsive device."""
    fake_device = device()
    await async_setup_gree(hass)

    async def run_update() -> None:
        freezer.tick(timedelta(seconds=MAX_EXPECTED_RESPONSE_TIME_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Update 2
    await run_update()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE

    # Update 3, 4, 5
    await run_update()
    await run_update()
    await run_update()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state == STATE_UNAVAILABLE

    fake_device.callbacks[Response.RESULT]({})
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.name == "fake-device-1"
    assert state.state != STATE_UNAVAILABLE


async def test_send_power_on(hass: HomeAssistant, discovery, device) -> None:
    """Test for sending power on command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF


async def test_send_power_off_device_timeout(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test for sending power off command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF


@pytest.mark.parametrize(
    ("units", "temperature"),
    [(METRIC_SYSTEM, 26), (US_CUSTOMARY_SYSTEM, 73)],
)
async def test_send_target_temperature(
    hass: HomeAssistant, discovery, device, units: UnitSystem, temperature
) -> None:
    """Test for sending target temperature command to the device."""
    hass.config.units = units

    device().power = True
    device().mode = HVAC_MODES_INVERSE.get(HVACMode.AUTO)

    fake_device = device()
    if units.temperature_unit == UnitOfTemperature.FAHRENHEIT:
        fake_device.temperature_units = 1

    await async_setup_gree(hass)

    # Make sure we're trying to test something that isn't the default
    assert fake_device.current_temperature != temperature

    hass.states.async_set(
        ENTITY_ID,
        "off",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: units.temperature_unit,
        },
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temperature,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE)
        == temperature
    )
    assert state.state == HVAC_MODES.get(fake_device.mode)


@pytest.mark.parametrize(
    ("temperature", "hvac_mode"),
    [
        (26, HVACMode.OFF),
        (26, HVACMode.HEAT),
        (26, HVACMode.COOL),
        (26, HVACMode.AUTO),
        (26, HVACMode.DRY),
        (26, HVACMode.FAN_ONLY),
    ],
)
async def test_send_target_temperature_with_hvac_mode(
    hass: HomeAssistant, discovery, device, temperature, hvac_mode
) -> None:
    """Test for sending target temperature command to the device alongside hvac mode."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temperature,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE)
        == temperature
    )
    assert state.state == hvac_mode


@pytest.mark.parametrize(
    ("units", "temperature"),
    [
        (METRIC_SYSTEM, 25),
        (US_CUSTOMARY_SYSTEM, 73),
        (US_CUSTOMARY_SYSTEM, 74),
    ],
)
async def test_send_target_temperature_device_timeout(
    hass: HomeAssistant, discovery, device, units: UnitSystem, temperature
) -> None:
    """Test sending target temperature command with device timeout."""
    hass.config.units = units
    if units.temperature_unit == UnitOfTemperature.FAHRENHEIT:
        device().temperature_units = 1
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temperature,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE)
        == temperature
    )


@pytest.mark.parametrize(
    ("units", "temperature"),
    [
        (METRIC_SYSTEM, 25),
        (US_CUSTOMARY_SYSTEM, 73),
        (US_CUSTOMARY_SYSTEM, 74),
    ],
)
async def test_update_target_temperature(
    hass: HomeAssistant, discovery, device, units: UnitSystem, temperature
) -> None:
    """Test for updating target temperature from the device."""
    hass.config.units = units
    if units.temperature_unit == UnitOfTemperature.FAHRENHEIT:
        device().temperature_units = 1
    device().target_temperature = temperature

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temperature,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE)
        == temperature
    )


@pytest.mark.parametrize(
    "preset", [PRESET_AWAY, PRESET_ECO, PRESET_SLEEP, PRESET_BOOST, PRESET_NONE]
)
async def test_send_preset_mode(hass: HomeAssistant, discovery, device, preset) -> None:
    """Test for sending preset mode command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.PRESET_MODE: preset},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == preset


async def test_send_invalid_preset_mode(hass: HomeAssistant, discovery, device) -> None:
    """Test for sending preset mode command to the device."""
    await async_setup_gree(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "invalid",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) != "invalid"


@pytest.mark.parametrize(
    "preset", [PRESET_AWAY, PRESET_ECO, PRESET_SLEEP, PRESET_BOOST, PRESET_NONE]
)
async def test_send_preset_mode_device_timeout(
    hass: HomeAssistant, discovery, device, preset
) -> None:
    """Test for sending preset mode command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.PRESET_MODE: preset},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == preset


@pytest.mark.parametrize(
    "preset", [PRESET_AWAY, PRESET_ECO, PRESET_SLEEP, PRESET_BOOST, PRESET_NONE]
)
async def test_update_preset_mode(
    hass: HomeAssistant, discovery, device, preset
) -> None:
    """Test for updating preset mode from the device."""
    device().steady_heat = preset == PRESET_AWAY
    device().power_save = preset == PRESET_ECO
    device().sleep = preset == PRESET_SLEEP
    device().turbo = preset == PRESET_BOOST

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == preset


@pytest.mark.parametrize(
    "hvac_mode",
    [
        HVACMode.OFF,
        HVACMode.AUTO,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT,
    ],
)
async def test_send_hvac_mode(
    hass: HomeAssistant, discovery, device, hvac_mode
) -> None:
    """Test for sending hvac mode command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == hvac_mode


@pytest.mark.parametrize(
    "hvac_mode",
    [HVACMode.AUTO, HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY, HVACMode.HEAT],
)
async def test_send_hvac_mode_device_timeout(
    hass: HomeAssistant, discovery, device, hvac_mode
) -> None:
    """Test for sending hvac mode command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == hvac_mode


@pytest.mark.parametrize(
    "hvac_mode",
    [
        HVACMode.OFF,
        HVACMode.AUTO,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT,
    ],
)
async def test_update_hvac_mode(
    hass: HomeAssistant, discovery, device, hvac_mode
) -> None:
    """Test for updating hvac mode from the device."""
    device().power = hvac_mode != HVACMode.OFF
    device().mode = HVAC_MODES_INVERSE.get(hvac_mode)

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == hvac_mode


@pytest.mark.parametrize(
    "fan_mode",
    [FAN_AUTO, FAN_LOW, FAN_MEDIUM_LOW, FAN_MEDIUM, FAN_MEDIUM_HIGH, FAN_HIGH],
)
async def test_send_fan_mode(hass: HomeAssistant, discovery, device, fan_mode) -> None:
    """Test for sending fan mode command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: fan_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == fan_mode


async def test_send_invalid_fan_mode(hass: HomeAssistant, discovery, device) -> None:
    """Test for sending fan mode command to the device."""
    await async_setup_gree(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.FAN_MODE: "invalid",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) != "invalid"


@pytest.mark.parametrize(
    "fan_mode",
    [FAN_AUTO, FAN_LOW, FAN_MEDIUM_LOW, FAN_MEDIUM, FAN_MEDIUM_HIGH, FAN_HIGH],
)
async def test_send_fan_mode_device_timeout(
    hass: HomeAssistant, discovery, device, fan_mode
) -> None:
    """Test for sending fan mode command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: fan_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == fan_mode


@pytest.mark.parametrize(
    "fan_mode",
    [FAN_AUTO, FAN_LOW, FAN_MEDIUM_LOW, FAN_MEDIUM, FAN_MEDIUM_HIGH, FAN_HIGH],
)
async def test_update_fan_mode(
    hass: HomeAssistant, discovery, device, fan_mode
) -> None:
    """Test for updating fan mode from the device."""
    device().fan_speed = FAN_MODES_INVERSE.get(fan_mode)

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == fan_mode


@pytest.mark.parametrize(
    "swing_mode",
    ["default", "full_swing", "fixed_upper", "fixed_lower"],
)
async def test_send_swing_mode(
    hass: HomeAssistant, discovery, device, swing_mode: str
) -> None:
    """Test for sending swing mode command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.SWING_MODE: swing_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) == swing_mode


async def test_send_invalid_swing_mode(hass: HomeAssistant, discovery, device) -> None:
    """Test for sending swing mode command to the device."""
    await async_setup_gree(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_SWING_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.SWING_MODE: "invalid",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) != "invalid"


@pytest.mark.parametrize(
    "swing_mode",
    ["default", "full_swing", "fixed_upper", "fixed_lower"],
)
async def test_send_swing_mode_device_timeout(
    hass: HomeAssistant, discovery, device, swing_mode: str
) -> None:
    """Test for sending swing mode command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.SWING_MODE: swing_mode},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) == swing_mode


@pytest.mark.parametrize(
    "vertical_swing",
    [VerticalSwing.Default, VerticalSwing.FullSwing, VerticalSwing.FixedUpper],
)
async def test_update_swing_mode(
    hass: HomeAssistant, discovery, device, vertical_swing: VerticalSwing
) -> None:
    """Test for updating swing mode from the device."""
    device().vertical_swing = vertical_swing

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_MODE)
        == VERTICAL_SWING_MODES_INVERSE[vertical_swing]
    )


@pytest.mark.parametrize(
    "swing_horizontal_mode",
    ["default", "full_swing", "left", "right"],
)
async def test_send_swing_horizontal_mode(
    hass: HomeAssistant, discovery, device, swing_horizontal_mode: str
) -> None:
    """Test for sending horizontal swing mode command to the device."""
    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_HORIZONTAL_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.SWING_HORIZONTAL_MODE: swing_horizontal_mode,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE)
        == swing_horizontal_mode
    )


async def test_send_invalid_swing_horizontal_mode(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test for sending an invalid horizontal swing mode command to the device."""
    await async_setup_gree(hass)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.SWING_HORIZONTAL_MODE: "invalid",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE)
        != "invalid"
    )


@pytest.mark.parametrize(
    "swing_horizontal_mode",
    ["default", "full_swing", "left", "right"],
)
async def test_send_swing_horizontal_mode_device_timeout(
    hass: HomeAssistant, discovery, device, swing_horizontal_mode: str
) -> None:
    """Test for sending horizontal swing mode command to the device with a device timeout."""
    device().push_state_update.side_effect = DeviceTimeoutError

    await async_setup_gree(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_HORIZONTAL_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.SWING_HORIZONTAL_MODE: swing_horizontal_mode,
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE)
        == swing_horizontal_mode
    )


@pytest.mark.parametrize(
    "horizontal_swing",
    [HorizontalSwing.Default, HorizontalSwing.FullSwing, HorizontalSwing.Left],
)
async def test_update_swing_horizontal_mode(
    hass: HomeAssistant, discovery, device, horizontal_swing: HorizontalSwing
) -> None:
    """Test for updating horizontal swing mode from the device."""
    device().horizontal_swing = horizontal_swing

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE)
        == HORIZONTAL_SWING_MODES_INVERSE[horizontal_swing]
    )


async def test_swing_mode_unknown_device_value(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test that an out-of-range vertical swing value from the device returns None."""
    device().vertical_swing = 99

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) is None


async def test_swing_horizontal_mode_unknown_device_value(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test that an out-of-range horizontal swing value from the device returns None."""
    device().horizontal_swing = 99

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE) is None
    )


async def test_coordinator_update_handler(
    hass: HomeAssistant, discovery, device
) -> None:
    """Test for coordinator update handler."""
    await async_setup_gree(hass)
    await hass.async_block_till_done()

    entity: GreeClimateEntity = hass.data[CLIMATE_DOMAIN].get_entity(ENTITY_ID)
    assert entity is not None

    # Initial state
    assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.min_temp == 8
    assert entity.max_temp == 30

    # Set unit to FAHRENHEIT
    device().temperature_units = 1
    entity.coordinator.async_set_updated_data(UnitOfTemperature.FAHRENHEIT)
    await hass.async_block_till_done()

    assert entity.native_temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert entity.min_temp == 46
    assert entity.max_temp == 86

    # Set unit back to CELSIUS
    device().temperature_units = 0
    entity.coordinator.async_set_updated_data(UnitOfTemperature.CELSIUS)
    await hass.async_block_till_done()

    assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.min_temp == 8
    assert entity.max_temp == 30


@pytest.mark.parametrize(
    "initial_state",
    [
        pytest.param((TemperatureUnits.F, 69, 68), id="cached-state"),
        pytest.param((None, None, None), id="delayed-state"),
    ],
)
@pytest.mark.parametrize("response", [Response.DATA, Response.RESULT])
async def test_fahrenheit_temperature_unit_sync(
    hass: HomeAssistant,
    device: MagicMock,
    initial_state: tuple[TemperatureUnits | None, int | None, int | None],
    response: Response,
) -> None:
    """Synchronize cached and newly received units before temperature commands."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    fake_device = device()
    (
        fake_device.temperature_units,
        fake_device.current_temperature,
        fake_device.target_temperature,
    ) = initial_state

    await async_setup_gree(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
        == initial_state[1]
    )
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == initial_state[2]
    )

    fake_device.temperature_units = TemperatureUnits.F
    fake_device.current_temperature = 69
    fake_device.target_temperature = 68
    fake_device.callbacks[response]({"TemUn": 1})
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 68
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 69
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 46
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 86
    assert (
        state.attributes[ClimateEntityStateAttribute.TEMPERATURE_UNIT]
        == UnitOfTemperature.FAHRENHEIT
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 70},
        blocking=True,
    )

    assert fake_device.target_temperature == 70
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 70


@patch("homeassistant.components.gree.PLATFORMS", [CLIMATE_DOMAIN])
async def test_registry_settings(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, snapshot: SnapshotAssertion
) -> None:
    """Test for entity registry settings (unique_id)."""
    entry = await async_setup_gree(hass)

    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert entries == snapshot


@patch("homeassistant.components.gree.PLATFORMS", [CLIMATE_DOMAIN])
async def test_entity_states(hass: HomeAssistant, snapshot: SnapshotAssertion) -> None:
    """Test for entity registry settings (unique_id)."""
    await async_setup_gree(hass)
    states = hass.states.async_all()
    assert states == snapshot
