"""The tests for the Modbus cover component."""

from unittest import mock

from pymodbus.exceptions import ModbusException
import pytest

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverState,
)
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.modbus.const import (
    CALL_TYPE_COIL,
    CALL_TYPE_REGISTER_HOLDING,
    CONF_DEVICE_ADDRESS,
    CONF_INPUT_TYPE,
    CONF_STATE_CLOSED,
    CONF_STATE_CLOSING,
    CONF_STATE_OPEN,
    CONF_STATE_OPENING,
    CONF_STATUS_REGISTER,
    CONF_STATUS_REGISTER_TYPE,
    DOMAIN,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_COVERS,
    CONF_NAME,
    CONF_PLATFORM,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    TargetKey,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, State
from homeassistant.setup import async_setup_component

from .conftest import TEST_ENTITY_NAME, ReadResult

ENTITY_ID = f"{COVER_DOMAIN}.{TEST_ENTITY_NAME}".replace(" ", "_")
ENTITY_ID2 = f"{ENTITY_ID}_2"


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_INPUT_TYPE: CALL_TYPE_COIL,
                }
            ]
        },
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_INPUT_TYPE: CALL_TYPE_REGISTER_HOLDING,
                    CONF_SLAVE: 10,
                    CONF_SCAN_INTERVAL: 20,
                }
            ]
        },
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_INPUT_TYPE: CALL_TYPE_REGISTER_HOLDING,
                    CONF_DEVICE_ADDRESS: 10,
                    CONF_SCAN_INTERVAL: 20,
                }
            ]
        },
    ],
)
async def test_config_cover(hass: HomeAssistant, mock_modbus) -> None:
    """Run configuration test for cover."""
    assert COVER_DOMAIN in hass.config.components


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_INPUT_TYPE: CALL_TYPE_COIL,
                    CONF_ADDRESS: 1234,
                    CONF_SLAVE: 1,
                },
            ],
        },
    ],
)
@pytest.mark.parametrize(
    ("register_words", "expected"),
    [
        (
            [0x00],
            CoverState.CLOSED,
        ),
        (
            [0x80],
            CoverState.CLOSED,
        ),
        (
            [0xFE],
            CoverState.CLOSED,
        ),
        (
            [0xFF],
            CoverState.OPEN,
        ),
        (
            [0x01],
            CoverState.OPEN,
        ),
    ],
)
async def test_coil_cover(hass: HomeAssistant, expected, mock_do_cycle) -> None:
    """Run test for given config."""
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_SLAVE: 1,
                },
            ],
        },
    ],
)
@pytest.mark.parametrize(
    ("register_words", "expected"),
    [
        (
            [0x00],
            CoverState.CLOSED,
        ),
        (
            [0x80],
            CoverState.OPEN,
        ),
        (
            [0xFE],
            CoverState.OPEN,
        ),
        (
            [0xFF],
            CoverState.OPEN,
        ),
        (
            [0x01],
            CoverState.OPEN,
        ),
    ],
)
async def test_register_cover(hass: HomeAssistant, expected, mock_do_cycle) -> None:
    """Run test for given config."""
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_STATUS_REGISTER_TYPE: CALL_TYPE_REGISTER_HOLDING,
                }
            ]
        },
    ],
)
async def test_service_cover_update(hass: HomeAssistant, mock_modbus_ha) -> None:
    """Run test for service homeassistant.update_entity."""
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSED
    mock_modbus_ha.read_holding_registers.return_value = ReadResult([0x01])
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN


STATUS_REGISTER_COVER_CONFIG = {
    CONF_COVERS: [
        {
            CONF_NAME: TEST_ENTITY_NAME,
            CONF_INPUT_TYPE: CALL_TYPE_COIL,
            CONF_ADDRESS: 1234,
            CONF_STATE_OPEN: 1,
            CONF_STATE_CLOSED: 0,
            CONF_STATE_OPENING: 2,
            CONF_STATE_CLOSING: 3,
            CONF_STATUS_REGISTER: 1234,
            CONF_STATUS_REGISTER_TYPE: CALL_TYPE_REGISTER_HOLDING,
            CONF_SCAN_INTERVAL: 0,
        }
    ]
}
COIL_COVER_CONFIG = {
    CONF_COVERS: [
        {
            CONF_NAME: TEST_ENTITY_NAME,
            CONF_INPUT_TYPE: CALL_TYPE_COIL,
            CONF_ADDRESS: 1234,
            CONF_SCAN_INTERVAL: 0,
        }
    ]
}


@pytest.mark.parametrize(
    ("do_config", "mock_test_state", "expected"),
    [
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.CLOSED),),
            CoverState.CLOSED,
            id="status-register-closed",
        ),
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.CLOSING),),
            CoverState.CLOSING,
            id="status-register-closing",
        ),
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.OPENING),),
            CoverState.OPENING,
            id="status-register-opening",
        ),
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.OPEN),),
            CoverState.OPEN,
            id="status-register-open",
        ),
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, STATE_UNAVAILABLE),),
            STATE_UNKNOWN,
            id="status-register-unavailable",
        ),
        pytest.param(
            STATUS_REGISTER_COVER_CONFIG,
            (State(ENTITY_ID, STATE_UNKNOWN),),
            STATE_UNKNOWN,
            id="status-register-unknown",
        ),
        pytest.param(
            COIL_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.CLOSED),),
            CoverState.CLOSED,
            id="coil-closed",
        ),
        pytest.param(
            COIL_COVER_CONFIG,
            (State(ENTITY_ID, CoverState.OPEN),),
            CoverState.OPEN,
            id="coil-open",
        ),
        pytest.param(
            COIL_COVER_CONFIG,
            (State(ENTITY_ID, STATE_UNAVAILABLE),),
            STATE_UNKNOWN,
            id="coil-unavailable",
        ),
        pytest.param(
            COIL_COVER_CONFIG,
            (State(ENTITY_ID, STATE_UNKNOWN),),
            STATE_UNKNOWN,
            id="coil-unknown",
        ),
    ],
    indirect=["mock_test_state"],
)
async def test_restore_state_cover(
    hass: HomeAssistant, mock_test_state, expected, mock_modbus_to_test_errors_config
) -> None:
    """Run test for cover restore state, before the first read.

    A coil cover without status register has no opening/closing states.
    """
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_STATUS_REGISTER_TYPE: CALL_TYPE_REGISTER_HOLDING,
                    CONF_SCAN_INTERVAL: 0,
                },
                {
                    CONF_NAME: f"{TEST_ENTITY_NAME} 2",
                    CONF_INPUT_TYPE: CALL_TYPE_COIL,
                    CONF_ADDRESS: 1235,
                    CONF_SCAN_INTERVAL: 0,
                },
            ]
        },
    ],
)
async def test_service_cover_move(hass: HomeAssistant, mock_modbus_ha) -> None:
    """Run test for service homeassistant.update_entity."""

    mock_modbus_ha.read_holding_registers.return_value = ReadResult([0x01])
    await hass.services.async_call(
        COVER_DOMAIN, CoverService.OPEN, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN

    mock_modbus_ha.read_holding_registers.return_value = ReadResult([0x00])
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSED

    await mock_modbus_ha.reset()
    mock_modbus_ha.read_holding_registers.side_effect = ModbusException("fail write_")
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert mock_modbus_ha.read_holding_registers.called
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_modbus_ha.read_coils.side_effect = ModbusException("fail write_")
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID2},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID2).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "do_config",
    [
        {
            CONF_COVERS: [
                {
                    CONF_NAME: TEST_ENTITY_NAME,
                    CONF_ADDRESS: 1234,
                    CONF_STATUS_REGISTER: 1235,
                    CONF_STATE_OPEN: [1, 5],
                    CONF_STATE_CLOSED: [0, 4],
                    CONF_STATE_OPENING: [2, 6],
                    CONF_STATE_CLOSING: [3, 7],
                    CONF_SCAN_INTERVAL: 0,
                }
            ]
        },
    ],
)
async def test_service_cover_state_lists(
    hass: HomeAssistant, mock_modbus_ha: mock.AsyncMock
) -> None:
    """Test cover states configured as lists of values."""
    for value, expected in (
        (4, CoverState.CLOSED),
        (6, CoverState.OPENING),
        (7, CoverState.CLOSING),
        (5, CoverState.OPEN),
    ):
        mock_modbus_ha.read_holding_registers.return_value = ReadResult([value])
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
        assert hass.states.get(ENTITY_ID).state == expected

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert mock_modbus_ha.write_register.call_args.kwargs["value"] == 0
    await hass.services.async_call(
        COVER_DOMAIN, CoverService.OPEN, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    assert mock_modbus_ha.write_register.call_args.kwargs["value"] == 1


async def test_no_discovery_info_cover(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup without discovery info."""
    assert COVER_DOMAIN not in hass.config.components
    assert await async_setup_component(
        hass,
        COVER_DOMAIN,
        {COVER_DOMAIN: {CONF_PLATFORM: DOMAIN}},
    )
    await hass.async_block_till_done()
    assert COVER_DOMAIN in hass.config.components
