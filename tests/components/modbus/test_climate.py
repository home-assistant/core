"""The tests for the Modbus climate component."""

import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_DIFFUSE,
    FAN_FOCUS,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MIDDLE,
    FAN_OFF,
    FAN_ON,
    FAN_TOP,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_ON,
    SWING_VERTICAL,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.modbus.const import (
    CONF_CLIMATES,
    CONF_CURRENT_TEMP_OFFSET,
    CONF_CURRENT_TEMP_SCALE,
    CONF_DATA_TYPE,
    CONF_DEVICE_ADDRESS,
    CONF_FAN_MODE_AUTO,
    CONF_FAN_MODE_HIGH,
    CONF_FAN_MODE_LOW,
    CONF_FAN_MODE_MEDIUM,
    CONF_FAN_MODE_OFF,
    CONF_FAN_MODE_ON,
    CONF_FAN_MODE_REGISTER,
    CONF_FAN_MODE_TOP,
    CONF_FAN_MODE_VALUES,
    CONF_HVAC_ACTION_COOLING,
    CONF_HVAC_ACTION_DEFROSTING,
    CONF_HVAC_ACTION_DRYING,
    CONF_HVAC_ACTION_FAN,
    CONF_HVAC_ACTION_HEATING,
    CONF_HVAC_ACTION_IDLE,
    CONF_HVAC_ACTION_OFF,
    CONF_HVAC_ACTION_PREHEATING,
    CONF_HVAC_ACTION_REGISTER,
    CONF_HVAC_ACTION_VALUES,
    CONF_HVAC_MODE_AUTO,
    CONF_HVAC_MODE_COOL,
    CONF_HVAC_MODE_DRY,
    CONF_HVAC_MODE_FAN_ONLY,
    CONF_HVAC_MODE_HEAT,
    CONF_HVAC_MODE_HEAT_COOL,
    CONF_HVAC_MODE_OFF,
    CONF_HVAC_MODE_REGISTER,
    CONF_HVAC_MODE_VALUES,
    CONF_HVAC_OFF_VALUE,
    CONF_HVAC_ON_VALUE,
    CONF_HVAC_ONOFF_COIL,
    CONF_HVAC_ONOFF_REGISTER,
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_SCALE,
    CONF_SWING_MODE_REGISTER,
    CONF_SWING_MODE_SWING_BOTH,
    CONF_SWING_MODE_SWING_HORIZ,
    CONF_SWING_MODE_SWING_OFF,
    CONF_SWING_MODE_SWING_ON,
    CONF_SWING_MODE_SWING_VERT,
    CONF_SWING_MODE_VALUES,
    CONF_TARGET_TEMP,
    CONF_TARGET_TEMP_OFFSET,
    CONF_TARGET_TEMP_SCALE,
    CONF_TARGET_TEMP_WRITE_REGISTERS,
    CONF_WRITE_REGISTERS,
    DOMAIN,
    DataType,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_NAME,
    CONF_OFFSET,
    CONF_PLATFORM,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
    CONF_TEMPERATURE_UNIT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, State
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .conftest import TEST_ENTITY_NAME, ReadResult

ENTITY_ID = f"{CLIMATE_DOMAIN}.{TEST_ENTITY_NAME}".replace(" ", "_")


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_DEVICE_ADDRESS: 10,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_SCAN_INTERVAL: 20,
                    CONF_DATA_TYPE: DataType.INT32,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 12,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 12,
                    CONF_TARGET_TEMP_WRITE_REGISTERS: True,
                    CONF_WRITE_REGISTERS: True,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: [130, 131, 132, 133, 135, 128, 129],
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 12,
                    CONF_HVAC_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_HVAC_MODE_VALUES: {
                            CONF_HVAC_MODE_OFF: 0,
                            CONF_HVAC_MODE_HEAT: 1,
                            CONF_HVAC_MODE_COOL: 2,
                            CONF_HVAC_MODE_HEAT_COOL: 3,
                            CONF_HVAC_MODE_DRY: 4,
                            CONF_HVAC_MODE_FAN_ONLY: 5,
                            CONF_HVAC_MODE_AUTO: 6,
                        },
                    },
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 12,
                    CONF_HVAC_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_WRITE_REGISTERS: True,
                        CONF_HVAC_MODE_VALUES: {
                            CONF_HVAC_MODE_OFF: 0,
                            CONF_HVAC_MODE_HEAT: 1,
                            CONF_HVAC_MODE_COOL: 2,
                            CONF_HVAC_MODE_HEAT_COOL: 3,
                            CONF_HVAC_MODE_DRY: 4,
                            CONF_HVAC_MODE_FAN_ONLY: 5,
                            CONF_HVAC_MODE_AUTO: 6,
                        },
                    },
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_MIN_TEMP: 23,
                    CONF_MAX_TEMP: 57,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_MIN_TEMP: -57,
                    CONF_MAX_TEMP: -23,
                }
            ],
        },
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 12,
                    CONF_HVAC_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_WRITE_REGISTERS: True,
                        CONF_HVAC_MODE_VALUES: {
                            CONF_HVAC_MODE_OFF: 0,
                            CONF_HVAC_MODE_HEAT: 1,
                            CONF_HVAC_MODE_COOL: 2,
                            CONF_HVAC_MODE_HEAT_COOL: 3,
                            CONF_HVAC_MODE_DRY: 4,
                            CONF_HVAC_MODE_FAN_ONLY: 5,
                            CONF_HVAC_MODE_AUTO: 6,
                        },
                    },
                    CONF_HVAC_ACTION_REGISTER: {
                        CONF_ADDRESS: 14,
                        CONF_HVAC_ACTION_VALUES: {
                            CONF_HVAC_ACTION_COOLING: 0,
                            CONF_HVAC_ACTION_DEFROSTING: 1,
                            CONF_HVAC_ACTION_DRYING: 2,
                            CONF_HVAC_ACTION_FAN: 3,
                            CONF_HVAC_ACTION_HEATING: 4,
                            CONF_HVAC_ACTION_IDLE: 5,
                            CONF_HVAC_ACTION_OFF: 6,
                            CONF_HVAC_ACTION_PREHEATING: 7,
                        },
                    },
                }
            ],
        },
    ],
)
async def test_config_climate(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for climate."""
    assert CLIMATE_DOMAIN in hass.config.components


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_HVAC_MODE_VALUES: {
                            CONF_HVAC_MODE_OFF: 0,
                            CONF_HVAC_MODE_HEAT: 1,
                            CONF_HVAC_MODE_COOL: 2,
                            CONF_HVAC_MODE_HEAT_COOL: 3,
                            CONF_HVAC_MODE_AUTO: 4,
                            CONF_HVAC_MODE_FAN_ONLY: 5,
                        },
                    },
                }
            ],
        },
    ],
)
async def test_config_hvac_mode_register(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for HVAC mode register."""
    state = hass.states.get(ENTITY_ID)
    assert HVACMode.OFF in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    assert (
        HVACMode.HEAT in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert (
        HVACMode.COOL in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert (
        HVACMode.HEAT_COOL
        in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert (
        HVACMode.AUTO in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert (
        HVACMode.FAN_ONLY
        in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_FAN_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_FAN_MODE_VALUES: {
                            CONF_FAN_MODE_ON: 0,
                            CONF_FAN_MODE_OFF: 1,
                            CONF_FAN_MODE_AUTO: 2,
                            CONF_FAN_MODE_LOW: 3,
                            CONF_FAN_MODE_MEDIUM: 4,
                            CONF_FAN_MODE_HIGH: 5,
                        },
                    },
                }
            ],
        },
    ],
)
async def test_config_fan_mode_register(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for Fan mode register."""
    state = hass.states.get(ENTITY_ID)
    assert FAN_ON in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_OFF in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_AUTO in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_LOW in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_MEDIUM in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_HIGH in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert FAN_TOP not in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    assert (
        FAN_MIDDLE not in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    )
    assert (
        FAN_DIFFUSE not in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
    )
    assert FAN_FOCUS not in state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_SWING_MODE_REGISTER: {
                        CONF_ADDRESS: 11,
                        CONF_SWING_MODE_VALUES: {
                            CONF_SWING_MODE_SWING_ON: 0,
                            CONF_SWING_MODE_SWING_OFF: 1,
                            CONF_SWING_MODE_SWING_BOTH: 2,
                            CONF_SWING_MODE_SWING_HORIZ: 3,
                            CONF_SWING_MODE_SWING_VERT: 4,
                        },
                    },
                }
            ],
        },
    ],
)
async def test_config_swing_mode_register(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for Fan mode register."""
    state = hass.states.get(ENTITY_ID)
    assert SWING_ON in state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES]
    assert SWING_OFF in state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES]
    assert SWING_BOTH in state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES]
    assert (
        SWING_HORIZONTAL
        in state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES]
    )
    assert (
        SWING_VERTICAL in state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES]
    )


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 11,
                }
            ],
        },
    ],
)
async def test_config_hvac_onoff_register(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for On/Off register."""
    state = hass.states.get(ENTITY_ID)
    assert HVACMode.OFF in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    assert (
        HVACMode.AUTO in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 11,
                }
            ],
        },
    ],
)
async def test_config_hvac_onoff_coil(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for On/Off coil."""
    state = hass.states.get(ENTITY_ID)
    assert HVACMode.OFF in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    assert (
        HVACMode.AUTO in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_REGISTER: 11,
                    CONF_HVAC_ON_VALUE: 0xAA,
                    CONF_HVAC_OFF_VALUE: 0xFF,
                }
            ],
        },
    ],
)
async def test_hvac_onoff_values(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for On/Off register values."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_modbus.write_register.assert_called_with(11, value=0xAA, device_id=10)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_modbus.write_register.assert_called_with(11, value=0xFF, device_id=10)


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_HVAC_ONOFF_COIL: 11,
                }
            ],
        },
    ],
)
async def test_hvac_onoff_coil(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for On/Off coil values."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_modbus.write_coil.assert_called_with(11, value=1, device_id=10)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_modbus.write_coil.assert_called_with(11, value=0, device_id=10)


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_SLAVE: 1,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_DATA_TYPE: DataType.INT32,
                },
            ],
        },
    ],
)
@pytest.mark.parametrize(
    ("register_words", "expected"),
    [
        (
            [0x00, 0x00],
            "auto",
        ),
    ],
)
async def test_temperature_climate(
    hass: HomeAssistant, expected, mock_do_cycle
) -> None:
    """Run test for given config."""
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_SLAVE: 1,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_DATA_TYPE: DataType.INT32,
                },
            ],
        },
    ],
)
@pytest.mark.parametrize(
    ("register_words", "expected"),
    [
        (
            None,
            "unavailable",
        ),
    ],
)
async def test_temperature_error(hass: HomeAssistant, expected, mock_do_cycle) -> None:
    """Run test for given config."""
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: [130, 131, 132, 133, 134, 135, 136],
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 1,
                                CONF_HVAC_MODE_DRY: 2,
                            },
                        },
                    },
                ]
            },
            HVACMode.COOL,
            [0x00],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 119,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 1,
                                CONF_HVAC_MODE_DRY: 2,
                            },
                        },
                    },
                ]
            },
            HVACMode.HEAT,
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 2,
                                CONF_HVAC_MODE_DRY: 3,
                            },
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                    },
                ]
            },
            HVACMode.OFF,
            [0x00],
        ),
    ],
)
async def test_service_climate_update(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Run test for service homeassistant.update_entity."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == result


@pytest.mark.parametrize(
    ("do_config", "result", "register_words", "coil_value"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: [130, 131, 132, 133, 134, 135, 136],
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 1,
                                CONF_HVAC_MODE_DRY: 2,
                            },
                        },
                        CONF_HVAC_ONOFF_COIL: 11,
                    },
                ]
            },
            HVACMode.COOL,
            [0x00],
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 119,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 1,
                                CONF_HVAC_MODE_DRY: 2,
                            },
                        },
                        CONF_HVAC_ONOFF_COIL: 11,
                    },
                ]
            },
            HVACMode.HEAT,
            [0x01],
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 0,
                                CONF_HVAC_MODE_HEAT: 2,
                                CONF_HVAC_MODE_DRY: 3,
                            },
                        },
                        CONF_HVAC_ONOFF_COIL: 11,
                    },
                ]
            },
            HVACMode.OFF,
            [0x00],
            [0x00],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_ONOFF_COIL: 11,
                    },
                ]
            },
            "unavailable",
            [0x00],
            None,
        ),
    ],
)
async def test_hvac_onoff_coil_update(
    hass: HomeAssistant, mock_modbus_ha, result, register_words, coil_value
) -> None:
    """Test climate update based on On/Off coil values."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)
    mock_modbus_ha.read_coils.return_value = ReadResult(coil_value)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == result


@pytest.mark.parametrize(
    (
        "do_config",
        "result_before",
        "coil_value_before",
        "result_after",
        "coil_value_after",
    ),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_HVAC_ONOFF_COIL: 11,
                    },
                ]
            },
            HVACMode.OFF,
            [0x00],
            HVACMode.AUTO,
            [0x01],
        ),
    ],
)
async def test_hvac_onoff_coil_transition_update(
    hass: HomeAssistant,
    mock_modbus_ha,
    result_before,
    coil_value_before,
    result_after,
    coil_value_after,
) -> None:
    """Test climate update based on On/Off coil values without hvacmode register."""
    mock_modbus_ha.read_coils.return_value = ReadResult(coil_value_before)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == result_before

    mock_modbus_ha.read_coils.return_value = ReadResult(coil_value_after)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == result_after


@pytest.mark.parametrize(
    (
        "do_config",
        "result_before",
        "register_value_before",
        "result_after",
        "register_value_after",
    ),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_HVAC_ONOFF_REGISTER: 11,
                    },
                ]
            },
            HVACMode.OFF,
            [0x00],
            HVACMode.AUTO,
            [0x01],
        ),
    ],
)
async def test_hvac_onoff_register_transition_update(
    hass: HomeAssistant,
    mock_modbus_ha,
    result_before,
    register_value_before,
    result_after,
    register_value_after,
) -> None:
    """Test climate update based on On/Off register values without hvacmode register."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(
        register_value_before
    )

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == result_before

    mock_modbus_ha.read_holding_registers.return_value = ReadResult(
        register_value_after
    )

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == result_after


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_ACTION_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_ACTION_VALUES: {
                                CONF_HVAC_ACTION_IDLE: 0,
                                CONF_HVAC_ACTION_HEATING: 1,
                            },
                        },
                    },
                ]
            },
            HVACAction.HEATING,
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_ACTION_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_ACTION_VALUES: {
                                CONF_HVAC_ACTION_COOLING: 0,
                                CONF_HVAC_ACTION_HEATING: 1,
                            },
                        },
                    },
                ]
            },
            HVACAction.COOLING,
            [0x00],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_HVAC_ACTION_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_ACTION_VALUES: {
                                CONF_HVAC_ACTION_OFF: 0,
                                CONF_HVAC_ACTION_DRYING: 1,
                            },
                        },
                    },
                ]
            },
            HVACAction.DRYING,
            [0x01],
        ),
    ],
)
async def test_service_climate_action_update(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Test HVAC action updates."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.HVAC_ACTION]
        == result
    )


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_LOW: 0,
                                CONF_FAN_MODE_MEDIUM: 1,
                                CONF_FAN_MODE_HIGH: 2,
                            },
                        },
                    },
                ]
            },
            FAN_LOW,
            [0x00],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_LOW: 0,
                                CONF_FAN_MODE_MEDIUM: 1,
                                CONF_FAN_MODE_HIGH: 2,
                            },
                        },
                    },
                ]
            },
            FAN_MEDIUM,
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_LOW: 0,
                                CONF_FAN_MODE_MEDIUM: 1,
                                CONF_FAN_MODE_HIGH: 2,
                            },
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                    },
                ]
            },
            FAN_HIGH,
            [0x02],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_LOW: 0,
                                CONF_FAN_MODE_MEDIUM: 1,
                                CONF_FAN_MODE_HIGH: 2,
                                CONF_FAN_MODE_TOP: 3,
                            },
                        },
                    },
                ]
            },
            FAN_TOP,
            [0x03],
        ),
    ],
)
async def test_service_climate_fan_update(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Run test for service homeassistant.update_entity."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.FAN_MODE]
        == result
    )


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_OFF: 0,
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_BOTH: 2,
                            },
                        },
                    },
                ]
            },
            SWING_BOTH,
            [0x02],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_OFF: 0,
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_VERT: 2,
                            },
                        },
                    },
                ]
            },
            SWING_ON,
            [0x01],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_OFF: 0,
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_HORIZ: 3,
                            },
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                    },
                ]
            },
            SWING_HORIZONTAL,
            [0x03],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_OFF: 0,
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_VERT: 2,
                                CONF_SWING_MODE_SWING_BOTH: 3,
                            },
                        },
                    },
                ]
            },
            SWING_OFF,
            [0x00],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 116,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_DATA_TYPE: DataType.INT32,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_OFF: 0,
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_VERT: 2,
                                CONF_SWING_MODE_SWING_BOTH: 3,
                            },
                        },
                    },
                ]
            },
            STATE_UNKNOWN,
            [0x05],
        ),
    ],
)
async def test_service_climate_swing_update(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Run test for service homeassistant.update_entity."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.SWING_MODE]
        == result
    )


@pytest.mark.parametrize(
    ("temperature", "result", "do_config"),
    [
        (
            31,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_DATA_TYPE: DataType.INT16,
                    }
                ]
            },
        ),
        (
            32,
            [0x00, 0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_DATA_TYPE: DataType.INT32,
                    }
                ]
            },
        ),
        (
            33.5,
            [0x00, 0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_DATA_TYPE: DataType.FLOAT32,
                    }
                ]
            },
        ),
        (
            "34",
            [0x00, 0x00, 0x00, 0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_DATA_TYPE: DataType.FLOAT64,
                    }
                ]
            },
        ),
        (
            25,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: [150, 151, 152, 153, 154, 155, 156],
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_DATA_TYPE: DataType.INT16,
                        CONF_TARGET_TEMP_WRITE_REGISTERS: True,
                    }
                ]
            },
        ),
    ],
)
async def test_service_climate_set_temperature(
    hass: HomeAssistant, temperature, result, mock_modbus_ha
) -> None:
    """Test set_temperature."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(result)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temperature,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    ("hvac_mode", "result", "do_config"),
    [
        (
            HVACMode.COOL,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 1,
                                CONF_HVAC_MODE_HEAT: 2,
                            },
                        },
                    }
                ]
            },
        ),
        (
            HVACMode.HEAT,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 1,
                                CONF_HVAC_MODE_HEAT: 2,
                            },
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                    }
                ]
            },
        ),
        (
            HVACMode.HEAT,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 1,
                                CONF_HVAC_MODE_HEAT: 2,
                            },
                            CONF_WRITE_REGISTERS: True,
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                    }
                ]
            },
        ),
        (
            HVACMode.OFF,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_HVAC_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_HVAC_MODE_VALUES: {
                                CONF_HVAC_MODE_COOL: 1,
                                CONF_HVAC_MODE_HEAT: 2,
                            },
                        },
                        CONF_HVAC_ONOFF_REGISTER: 119,
                        CONF_WRITE_REGISTERS: True,
                    }
                ]
            },
        ),
    ],
)
async def test_service_set_hvac_mode(
    hass: HomeAssistant, hvac_mode, result, mock_modbus_ha
) -> None:
    """Test set HVAC mode."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(result)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    ("fan_mode", "result", "do_config"),
    [
        (
            FAN_OFF,
            [0x02],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_ON: 1,
                                CONF_FAN_MODE_OFF: 2,
                            },
                        },
                    }
                ]
            },
        ),
        (
            FAN_ON,
            [0x01],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_FAN_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_FAN_MODE_VALUES: {
                                CONF_FAN_MODE_ON: 1,
                                CONF_FAN_MODE_OFF: 2,
                            },
                        },
                    }
                ]
            },
        ),
    ],
)
async def test_service_set_fan_mode(
    hass: HomeAssistant, fan_mode, result, mock_modbus_ha
) -> None:
    """Test set Fan mode."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(result)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.FAN_MODE: fan_mode,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    ("swing_mode", "result", "do_config"),
    [
        (
            SWING_OFF,
            [0x00],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: [118],
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_OFF: 0,
                            },
                        },
                    }
                ]
            },
        ),
        (
            SWING_ON,
            [0x01],
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SWING_MODE_REGISTER: {
                            CONF_ADDRESS: 118,
                            CONF_SWING_MODE_VALUES: {
                                CONF_SWING_MODE_SWING_ON: 1,
                                CONF_SWING_MODE_SWING_OFF: 0,
                            },
                        },
                    }
                ]
            },
        ),
    ],
)
async def test_service_set_swing_mode(
    hass: HomeAssistant, swing_mode, result, mock_modbus_ha
) -> None:
    """Test set Swing mode."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(result)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.SWING_MODE: swing_mode,
        },
        blocking=True,
    )


test_value = State(ENTITY_ID, 35)
test_value.attributes = {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 37}


# Due to fact that modbus now reads imidiatly after connect and the
# fixture do not return until connected, it is not possible to
# test the restore.
# THIS IS WORK TBD.
@pytest.mark.skip
@pytest.mark.parametrize(
    "mock_test_state",
    [(test_value,)],
    indirect=True,
)
@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SCAN_INTERVAL: 0,
                }
            ],
        },
    ],
)
async def test_restore_state_climate(
    hass: HomeAssistant, mock_test_state, mock_modbus
) -> None:
    """Run test for sensor restore state."""
    state = hass.states.get(ENTITY_ID)
    assert state.state == HVACMode.AUTO
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 37


@pytest.mark.parametrize(
    ("mock_test_state", "do_config"),
    [
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17,
                        "temperature_unit": UnitOfTemperature.CELSIUS,
                    },
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "C",
                    }
                ],
            },
            id="celsius_to_celsius",
        ),
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17,
                        "temperature_unit": UnitOfTemperature.CELSIUS,
                    },
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "F",
                    }
                ],
            },
            id="celsius_to_fahrenheit",
        ),
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 63,
                        "temperature_unit": UnitOfTemperature.FAHRENHEIT,
                    },
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "C",
                    }
                ],
            },
            id="fahrenheit_to_celsius",
        ),
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 63,
                        "temperature_unit": UnitOfTemperature.FAHRENHEIT,
                    },
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "F",
                    }
                ],
            },
            id="fahrenheit_to_fahrenheit",
        ),
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17},
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "C",
                    }
                ],
            },
            id="legacy_to_celsius",
        ),
        pytest.param(
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17},
                ),
            ),
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 117,
                        CONF_ADDRESS: 117,
                        CONF_TEMPERATURE_UNIT: "F",
                    }
                ],
            },
            id="legacy_to_fahrenheit",
        ),
    ],
    indirect=["mock_test_state"],
)
@pytest.mark.usefixtures("mock_test_state", "mock_modbus_to_test_errors_config")
async def test_restore_temperature_unit(hass: HomeAssistant) -> None:
    """Test restoration uses the saved unit, falling back to the configured unit."""
    # The fixture does not poll, so the restored target temperature is kept.
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 17


@pytest.fixture(name="stored_climate_data")
def stored_climate_data_fixture(hass: HomeAssistant) -> None:
    """Mock a last state with climate extra data on a Fahrenheit system."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    ENTITY_ID,
                    HVACMode.AUTO,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 99,
                        "temperature_unit": UnitOfTemperature.FAHRENHEIT,
                    },
                ),
                {
                    "native_current_temperature": None,
                    "native_target_temperature": 25,
                    "native_target_temperature_high": None,
                    "native_target_temperature_low": None,
                    "native_temperature_unit": UnitOfTemperature.CELSIUS,
                },
            ),
        ),
    )


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_TEMPERATURE_UNIT: "C",
                }
            ],
        },
    ],
)
@pytest.mark.usefixtures("stored_climate_data", "mock_modbus_to_test_errors_config")
async def test_restore_temperature_from_extra_data(hass: HomeAssistant) -> None:
    """Test the target temperature is restored from the stored native value."""
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 77


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 117,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                }
            ],
        },
    ],
)
@pytest.mark.parametrize(
    ("config_addon", "register_words"),
    [
        (
            {
                CONF_DATA_TYPE: DataType.INT16,
            },
            [7, 9],
        ),
        (
            {
                CONF_DATA_TYPE: DataType.INT32,
            },
            [7],
        ),
    ],
)
async def test_wrong_unpack_climate(hass: HomeAssistant, mock_do_cycle) -> None:
    """Run test for sensor."""
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_no_discovery_info_climate(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup without discovery info."""
    assert CLIMATE_DOMAIN not in hass.config.components
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {CLIMATE_DOMAIN: {CONF_PLATFORM: DOMAIN}},
    )
    await hass.async_block_till_done()
    assert CLIMATE_DOMAIN in hass.config.components


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                    },
                ]
            },
            17,
            [17],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_SCALE: 10,
                        CONF_OFFSET: 20,
                    },
                ]
            },
            30,
            [1],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_CURRENT_TEMP_SCALE: 2,
                        CONF_CURRENT_TEMP_OFFSET: 10,
                    },
                ]
            },
            30,
            [10],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_CURRENT_TEMP_SCALE: 1,
                        CONF_CURRENT_TEMP_OFFSET: 10,
                    },
                ]
            },
            20,
            [10],
        ),
    ],
)
async def test_update_current_temp_scale_and_offset(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Test current temperature scaling/offset configurations."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes.get("current_temperature") == result


@pytest.mark.parametrize(
    ("do_config", "result", "register_words"),
    [
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                    },
                ]
            },
            17,
            [17],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_TARGET_TEMP_SCALE: 1,
                        CONF_TARGET_TEMP_OFFSET: 0,
                    },
                ]
            },
            10,
            [10],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_SCALE: 0.1,
                        CONF_OFFSET: 5,
                    },
                ]
            },
            26,
            [210],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_SCALE: 1,
                        CONF_OFFSET: 2,
                    },
                ]
            },
            12,
            [10],
        ),
        (
            {
                CONF_CLIMATES: [
                    {
                        CONF_NAME: TEST_ENTITY_NAME,
                        CONF_TARGET_TEMP: 120,
                        CONF_ADDRESS: 117,
                        CONF_SLAVE: 10,
                        CONF_SCAN_INTERVAL: 0,
                        CONF_TARGET_TEMP_SCALE: 1,
                        CONF_TARGET_TEMP_OFFSET: 2,
                    },
                ]
            },
            12,
            [10],
        ),
    ],
)
async def test_update_target_temp_scale_and_offset(
    hass: HomeAssistant, mock_modbus_ha, result, register_words
) -> None:
    """Test target temperature scaling/offset configurations."""
    mock_modbus_ha.read_holding_registers.return_value = ReadResult(register_words)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes.get("temperature") == result


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_CLIMATES: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_TARGET_TEMP: 120,
                    CONF_ADDRESS: 117,
                    CONF_SLAVE: 10,
                    CONF_SCAN_INTERVAL: 0,
                    CONF_TARGET_TEMP_SCALE: 0,
                    CONF_TARGET_TEMP_OFFSET: 2,
                }
            ]
        },
    ],
)
async def test_err_config_climate(
    hass: HomeAssistant, mock_modbus_to_test_errors_config
) -> None:
    """Run a wrong configuration test for climate."""
    assert CLIMATE_DOMAIN not in hass.config.components
