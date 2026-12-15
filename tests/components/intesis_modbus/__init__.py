"""Tests for the Intesis Modbus integration."""

from intesis_gw_modbus import MODELS
from modbus_connection.mock import MockModbusUnit

from homeassistant.components.intesis_modbus.const import (
    CONF_BAUDRATE,
    CONF_HAS_VANE,
    CONF_MODEL,
    CONF_TEMPERATURE_FORMAT,
    CONF_UNIT_ID,
)
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_PORT, CONF_TYPE

INIT_VALUE = 0x8000

MOCK_USER_INPUT = {CONF_DEVICE: "/dev/ttyUSB0", CONF_BAUDRATE: 9600, CONF_UNIT_ID: 1}
MOCK_ENTRY_DATA = {
    CONF_TYPE: "serial",
    **MOCK_USER_INPUT,
    CONF_MODEL: "INMBSMHI001R000",
    CONF_TEMPERATURE_FORMAT: "decicelsius",
}
MOCK_ENTRY_OPTIONS = {CONF_HAS_VANE: True}

MOCK_TCP_INPUT = {CONF_HOST: "192.168.1.50", CONF_PORT: 502, CONF_UNIT_ID: 1}
MOCK_TCP_ENTRY_DATA = {
    CONF_TYPE: "tcp",
    **MOCK_TCP_INPUT,
    CONF_MODEL: "INMBSMHI001R000",
    CONF_TEMPERATURE_FORMAT: "decicelsius",
}

# A healthy MHI single-unit gateway, DIP switches on x10 °C.
SINGLE_UNIT_REGISTERS: dict[int, int] = {
    0: 1,  # on
    1: 1,  # heat
    2: 2,  # medium
    3: 10,  # swing
    4: 215,  # setpoint 21.5 °C
    5: 203,  # ambient 20.3 °C
    6: 0,  # window contact closed
    7: 0,  # gateway enabled
    8: 0,  # remote control enabled
    9: 1234,  # operation hours
    10: 0,  # no alarm
    11: 0,  # no error
    13: 30,  # window timeout
    14: 2,  # baud rate code
    15: 1,  # slave address
    21: 4,  # four fan speeds
    22: INIT_VALUE,  # no external temperature
    23: 215,  # real setpoint
    24: 300,  # max setpoint
    25: 160,  # min setpoint
    31: 0,  # window closed
    46: 0,  # remote unlock
    48: 0x0012,  # switch value
    49: 0x0F00,  # MHI device id
    50: 0x0014,  # software version 20
    55: 3,  # undervoltage hours
    60: 125,  # outdoor intake 12.5 °C
    65: INIT_VALUE,  # no input reference
    66: 240,  # return path 24.0 °C
    81: 0,  # error address
    97: 0,  # periodic sendings not blocked
    98: 0,  # slave
}

# A healthy INMBSDAI001R000, DIP switches on x1 °C: only the registers the
# Daikin manual documents.
DAIKIN_REGISTERS: dict[int, int] = {
    0: 1,  # on
    1: 4,  # cool
    2: 3,  # high
    3: 5,  # position 5
    4: 22,  # setpoint 22 °C
    5: 24,  # ambient 24 °C
    6: 0,  # window contact closed
    7: 0,  # gateway enabled
    8: 0,  # remote control enabled
    9: 321,  # operation hours
    10: 0,  # no alarm
    11: 0,  # no error
    13: 30,  # window timeout
    14: 2,  # baud rate code
    15: 1,  # slave address
    21: 3,  # three fan speeds
    22: INIT_VALUE,  # no external temperature
    23: 22,  # real setpoint
    26: 0,  # left/right vane auto
    48: 0x0012,  # switch value
    49: 0x0801,  # Daikin device id
    50: 0x000F,  # software version 15
    55: 3,  # undervoltage hours
    81: 0,  # error address
    97: 0,  # periodic sendings not blocked
}

# A healthy INMBSHIT001R000, DIP switches on x10 °C: only the readable
# registers the Hitachi manual documents.
HITACHI_REGISTERS: dict[int, int] = {
    0: 1,  # on
    1: 1,  # heat
    2: 4,  # super-high
    3: 7,  # position 7
    4: 215,  # setpoint 21.5 °C
    5: 203,  # ambient 20.3 °C
    6: 0,  # window contact closed
    7: 0,  # gateway enabled
    8: 0,  # remote control enabled
    9: 4321,  # operation hours
    10: 0,  # no alarm
    11: 0,  # no error
    13: 30,  # window timeout
    14: 2,  # baud rate code
    15: 1,  # slave address
    21: 4,  # four fan speeds
    22: INIT_VALUE,  # no external temperature
    23: 215,  # real setpoint
    24: 320,  # max setpoint
    25: 170,  # min setpoint
    31: 0,  # window closed
    48: 0x0012,  # switch value
    49: 0x1400,  # Hitachi device id
    50: 0x0010,  # software version 16
    66: 240,  # return path 24.0 °C
    81: 0,  # error address
    98: 1,  # master
}

# The same gateway during the two minutes after it powers up, as read off an
# INMBSMHI001R000: only the temperatures hold the initialisation value.


def brand_registers(model: str) -> dict[int, int]:
    """Return a healthy gateway of a model, with only its brand's registers.

    The values are those of the MHI gateway where the brand has the register,
    and 0 in the registers only other brands have.
    """
    brand = MODELS[model].brand
    assert brand.device_id is not None
    return {
        int(register): SINGLE_UNIT_REGISTERS.get(register, 0)
        for register in brand.registers
    } | {49: brand.device_id}


INITIALISING_REGISTERS: dict[int, int] = SINGLE_UNIT_REGISTERS | {
    0: 0,  # reads off
    1: 0,  # reads auto
    2: 0,  # reads auto
    3: 0,
    4: INIT_VALUE,
    5: INIT_VALUE,
    10: 1,  # reads as an alarm
    11: 65532,  # initialising
    22: INIT_VALUE,
    23: INIT_VALUE,
    25: 180,  # the limit of the mode it reads
    46: 0,
    60: INIT_VALUE,
    65: INIT_VALUE,
    66: INIT_VALUE,
}


def seed_single_unit(unit: MockModbusUnit) -> None:
    """Seed a healthy single-unit gateway."""
    for address, value in SINGLE_UNIT_REGISTERS.items():
        unit.holding[address] = value


def seed_initialising_single_unit(unit: MockModbusUnit) -> None:
    """Seed a single-unit gateway that is still initialising."""
    for address, value in INITIALISING_REGISTERS.items():
        unit.holding[address] = value
