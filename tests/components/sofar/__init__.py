"""Tests for the Sofar integration."""

from datetime import datetime

from modbus_connection import IllegalDataAddressError
from modbus_connection.mock import MockModbusUnit, WriteEvent

from homeassistant.components.sofar.const import (
    CONF_BAUDRATE,
    CONF_UNIT_ID,
    DEFAULT_BAUDRATE,
    TYPE_SERIAL,
    TYPE_TCP,
)
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_PORT, CONF_TYPE

MOCK_SERIAL = "SS2ES104N5S445"
MOCK_MODEL = "4.4 KTLX-G3"
MOCK_HYBRID_SERIAL = "SP1XXES100XX"
MOCK_HYBRID_MODEL = "HYDxxKTL-3P"
MOCK_UNRECOGNIZED_SERIAL = "ZZ1XXES100XX"

MOCK_HW_VERSION = "V100"
MOCK_SW_VERSION = "V220"

MOCK_TCP_INPUT = {
    CONF_HOST: "192.168.1.100",
    CONF_PORT: 502,
    CONF_UNIT_ID: 1,
}

MOCK_ENTRY_DATA = {CONF_TYPE: TYPE_TCP, **MOCK_TCP_INPUT}

MOCK_SERIAL_INPUT = {
    CONF_DEVICE: "/dev/ttyUSB0",
    CONF_BAUDRATE: DEFAULT_BAUDRATE,
    CONF_UNIT_ID: 1,
}
MOCK_SERIAL_ENTRY_DATA = {CONF_TYPE: TYPE_SERIAL, **MOCK_SERIAL_INPUT}

FAULT_LOG_REGISTER = 0x1480
PACK_SELECT_REGISTER = 0x9020
ONLINE_GROUPS_REGISTER = 0x9022


def _seed_string(unit: MockModbusUnit, address: int, words: int, text: str) -> None:
    """Encode ASCII across consecutive registers, two characters each."""
    padded = text.ljust(words * 2, "\x00")
    for i in range(words):
        hi, lo = ord(padded[2 * i]), ord(padded[2 * i + 1])
        unit.holding[address + i] = (hi << 8) | lo


def _seed_common(unit: MockModbusUnit, serial: str) -> None:
    """Seed identity, run state and grid frequency: every model has these."""
    _seed_string(unit, 0x0445, 7, serial)
    _seed_string(unit, 0x044D, 2, MOCK_HW_VERSION)
    _seed_string(unit, 0x044F, 4, MOCK_SW_VERSION)
    unit.holding[0x0404] = 2  # Running
    unit.holding[0x0484] = 5000  # 50.00 Hz


def seed_pv_inverter(unit: MockModbusUnit, serial: str = MOCK_SERIAL) -> None:
    """Seed a PV-only inverter: identify(), power control, PV strings."""
    _seed_common(unit, serial)
    unit.holding[0x1105] = 0  # active power control -> nothing armed
    unit.holding[0x0586] = 250  # pv_power_1 -> 2.5 kW
    unit.holding[0x0589] = 180  # pv_power_2 -> 1.8 kW
    unit.holding[0x05C4] = 43  # pv_power_total -> 4.3 kW
    unit.holding[0x0686] = 0  # solar_generation_total high word
    unit.holding[0x0687] = 150  # solar_generation_total low word -> 15.0 kWh
    unit.holding[0x0684] = 0  # solar_generation_today high word
    unit.holding[0x0685] = 1000  # solar_generation_today low word -> 10.0 kWh


def seed_fault_log(unit: MockModbusUnit, *entries: tuple[int, datetime]) -> None:
    """Write the inverter's fault log, newest entry first."""
    for number, (fault_id, when) in enumerate(entries):
        address = FAULT_LOG_REGISTER + 4 * number
        unit.holding[address] = fault_id
        unit.holding[address + 1] = (when.year - 2000) << 8 | when.month
        unit.holding[address + 2] = when.day << 8 | when.hour
        unit.holding[address + 3] = when.minute << 8 | when.second


def deny_meter_energy(unit: MockModbusUnit) -> None:
    """Seed a model that denies the meter block from 0x0688 on."""
    # Bits 0-3 must stay set, or the mask is ignored and denies nothing.
    unit.holding[0x0683] = 0x00FF


def serve_meter_energy(unit: MockModbusUnit) -> None:
    """Seed a model that serves the whole meter block."""
    unit.holding[0x0683] = 0xFFFF  # 0x0680-0x068F
    unit.holding[0x0682] = 0x000F  # 0x0690-0x0693
    unit.holding[0x068B] = 10000  # load_consumption_total -> 1000.0 kWh


def deny_charge_cutoff(unit: MockModbusUnit) -> None:
    """Seed a battery config mask that leaves out 0x105B."""
    unit.holding[0x1042] = 0x0000


def refuse_battery_config_mask(unit: MockModbusUnit) -> None:
    """Seed a model that publishes no battery config mask."""
    unit.fail_read(0x1040, IllegalDataAddressError())


def declare_pv_in_masks(unit: MockModbusUnit) -> None:
    """Seed masks declaring a three-phase PV model with two strings."""
    # Each mask's lowest word sits at base+3; bits 0-3 make it usable.
    unit.holding[0x0482] = 0x0100  # 0x0498, the second phase, is served
    unit.holding[0x0483] = 0x000F
    unit.holding[0x0583] = 0x000F  # no string past the second
    unit.holding[0x0603] = 0x000F  # 0x0604, the first battery, is denied


def seed_hybrid_inverter(
    unit: MockModbusUnit, serial: str = MOCK_HYBRID_SERIAL
) -> None:
    """Seed a hybrid inverter with battery strings 1 and 3 wired, 2 absent."""
    _seed_common(unit, serial)
    unit.holding[0x0604] = 520  # battery_voltage_1 -> 52.0 V
    unit.holding[0x0608] = 87  # battery_capacity_1 -> 87%
    unit.holding[0x0612] = 515  # battery_voltage_3 -> 51.5 V
    unit.holding[0x0616] = 85  # battery_capacity_3 -> 85%
    unit.holding[0x104D] = 73  # depth of discharge -> 27% on-grid cut-off
    unit.holding[0x104E] = 90  # end of discharge -> 10% off-grid cut-off
    unit.holding[0x1052] = 5  # EPS buffer -> 15% off-grid recovery
    unit.holding[0x1042] = 0x0800  # 0x105B, the charge cut-off, is served
    unit.holding[0x1043] = 0x000F
    unit.holding[0x105B] = 95  # charge cut-off -> 95%
    unit.holding[0x1101] = 0x1800
    unit.holding[0x1103] = 0x000F
    unit.holding[0x1120] = 8
    unit.holding[0x112B] = 0b10
    unit.holding[0x112C] = 70


def answer_self_use_saves(unit: MockModbusUnit) -> None:
    """Report every save of the time-of-use rule view as done."""
    unit.on_write(lambda event: unit.holding.update({0x112F: 0}))


def seed_battery_tower(unit: MockModbusUnit, groups: int) -> None:
    """Seed a BTS tower of one-pack groups that switches on selection."""
    _seed_string(unit, 0x9007, 4, "BTS 5K")
    unit.holding[0x900B] = 10033  # BMS version
    unit.holding[0x900D] = groups << 8 | 1  # groups, one pack each
    unit.holding[ONLINE_GROUPS_REGISTER] = (1 << groups) - 1

    def serve(selection: int) -> None:
        """Answer for the selected pack, each group a little different."""
        group = selection >> 8
        unit.holding[0x9044] = selection
        _seed_string(unit, 0x9048, 9, f"PACK{group}")
        for cell in range(16):
            unit.holding[0x9051 + cell] = 3300 + cell  # 3.300 V and up
        unit.holding[0x9069] = 3315  # highest cell -> 3.315 V
        unit.holding[0x906A] = 3300  # lowest cell -> 3.300 V
        for sensor, tenths in enumerate((294, 284, 279, 271)):
            unit.holding[0x906B + sensor] = tenths
        unit.holding[0x906F] = 443  # MOSFET -> 44.3 °C
        unit.holding[0x9070] = 446  # internal -> 44.6 °C
        unit.holding[0x9072] = 978 + group  # remaining -> 97.8 Ah and up
        unit.holding[0x9073] = 1027  # full charge -> 102.7 Ah
        unit.holding[0x9074] = 64 + group  # charge cycles
        unit.holding[0x907C] = 16  # cells in series

    def select(event: WriteEvent) -> None:
        """Switch packs the way the tower does on an inquiry write."""
        if event.address == PACK_SELECT_REGISTER:
            serve(event.values[0])

    serve(0)
    unit.on_write(select)
