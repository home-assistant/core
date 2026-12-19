"""Fixtures for the Velbus tests."""

import asyncio
from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from velbusaio.channels import (
    Blind,
    Button,
    ButtonCounter,
    Dimmer,
    Relay,
    SensorNumber,
    Temperature,
)
from velbusaio.channels.edgelit import EdgeLitAmbient, EdgeLitFeedbackSteady
from velbusaio.channels.led_pwm import LedPwmRgb, LedPwmRgbw
from velbusaio.config import ConfigParameter
from velbusaio.module import Module
from velbusaio.properties import (
    BusErrorTx,
    LightValue,
    PSUCurrent,
    PSULoad,
    PSUPower,
    PSUVoltage,
    SelectedProgram,
)

from homeassistant.components.velbus import VelbusConfigEntry
from homeassistant.components.velbus.const import DOMAIN
from homeassistant.const import CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant

from .const import PORT_TCP


def _mock_force_inhibit_flag(channel: AsyncMock, flag: str) -> None:
    """Set a force/inhibit status flag on a spec'd channel mock."""
    try:
        getattr(channel, flag).return_value = False
    except AttributeError:
        setattr(channel, flag, MagicMock(return_value=False))


def _mock_force_inhibit_params(
    channel: AsyncMock,
    *,
    forced_on_key: str = "forced_on",
    forced_off_key: str = "forced_off",
) -> None:
    """Attach inhibit / forced ConfigParameter mocks for switch platform tests."""
    for flag in ("is_inhibit", "is_forced_on", "is_forced_off"):
        _mock_force_inhibit_flag(channel, flag)
    for setter in ("set_inhibit", "set_forced_on", "set_forced_off"):
        if not hasattr(channel, setter):
            setattr(channel, setter, AsyncMock())
    try:
        get_config_parameters = channel.get_config_parameters
    except AttributeError:
        get_config_parameters = MagicMock()
        channel.get_config_parameters = get_config_parameters

    async def _get_inhibit() -> bool:
        return channel.is_inhibit()

    async def _get_forced_on() -> bool:
        return channel.is_forced_on()

    async def _get_forced_off() -> bool:
        return channel.is_forced_off()

    channel_num = channel.get_channel_number.return_value
    get_config_parameters.return_value = [
        ConfigParameter(
            key="inhibit",
            label="Inhibit",
            kind="bool",
            getter=_get_inhibit,
            setter=channel.set_inhibit,
            channel=channel_num,
        ),
        ConfigParameter(
            key=forced_on_key,
            label="Forced on",
            kind="bool",
            getter=_get_forced_on,
            setter=channel.set_forced_on,
            channel=channel_num,
        ),
        ConfigParameter(
            key=forced_off_key,
            label="Forced off",
            kind="bool",
            getter=_get_forced_off,
            setter=channel.set_forced_off,
            channel=channel_num,
        ),
    ]


@pytest.fixture(name="controller")
def mock_controller(
    mock_button: AsyncMock,
    mock_relay: AsyncMock,
    mock_temperature: AsyncMock,
    mock_select: AsyncMock,
    mock_buttoncounter: AsyncMock,
    mock_gascounter: AsyncMock,
    mock_watercounter: AsyncMock,
    mock_sensornumber: AsyncMock,
    mock_lightsensor: AsyncMock,
    mock_bus_error: AsyncMock,
    mock_psu_power: AsyncMock,
    mock_psu_voltage: AsyncMock,
    mock_psu_current: AsyncMock,
    mock_psu_load: AsyncMock,
    mock_dimmer: AsyncMock,
    mock_module_no_subdevices: AsyncMock,
    mock_module_subdevices: AsyncMock,
    mock_cover: AsyncMock,
    mock_cover_no_position: AsyncMock,
    mock_edge_ambient: MagicMock,
    mock_led_pwm_rgbw: MagicMock,
) -> Generator[AsyncMock]:
    """Mock a successful velbus controller."""
    with (
        patch("homeassistant.components.velbus.Velbus", autospec=True) as controller,
        patch(
            "homeassistant.components.velbus.config_flow.velbusaio.controller.Velbus",
            new=controller,
        ),
    ):
        cont = controller.return_value
        cont.get_all_binary_sensor.return_value = [mock_button]
        cont.get_all_button.return_value = [mock_button]
        cont.get_all_switch.return_value = [mock_relay]
        cont.get_all_climate.return_value = [mock_temperature]
        cont.get_all_select.return_value = [mock_select]
        cont.get_all_sensor.return_value = [
            mock_buttoncounter,
            mock_gascounter,
            mock_watercounter,
            mock_temperature,
            mock_sensornumber,
            mock_lightsensor,
            mock_bus_error,
            mock_psu_power,
            mock_psu_voltage,
            mock_psu_current,
            mock_psu_load,
        ]
        cont.get_all_light.return_value = [mock_dimmer]
        cont.get_all_led_pwm_light.return_value = [mock_led_pwm_rgbw]
        cont.get_all_edge_lit.return_value = [mock_edge_ambient]
        cont.get_all_led.return_value = [mock_button]
        cont.get_all_cover.return_value = [mock_cover, mock_cover_no_position]
        cont.get_modules.return_value = {
            1: mock_module_no_subdevices,
            2: mock_module_no_subdevices,
            3: mock_module_no_subdevices,
            4: mock_module_no_subdevices,
            99: mock_module_subdevices,
        }
        cont.get_module.return_value = mock_module_subdevices
        cont._module_found_callbacks = []
        cont._scan_complete_callbacks = []
        cont._connect_callbacks = []

        def add_module_found_callback(callback) -> None:
            cont._module_found_callbacks.append(callback)

        def remove_module_found_callback(callback) -> None:
            cont._module_found_callbacks.remove(callback)

        def add_scan_complete_callback(callback) -> None:
            cont._scan_complete_callbacks.append(callback)

        def remove_scan_complete_callback(callback) -> None:
            cont._scan_complete_callbacks.remove(callback)

        def add_connect_callback(callback) -> None:
            cont._connect_callbacks.append(callback)

        def remove_connect_callback(callback) -> None:
            cont._connect_callbacks.remove(callback)

        cont.add_module_found_callback = MagicMock(
            side_effect=add_module_found_callback
        )
        cont.remove_module_found_callback = MagicMock(
            side_effect=remove_module_found_callback
        )
        cont.add_scan_complete_callback = MagicMock(
            side_effect=add_scan_complete_callback
        )
        cont.remove_scan_complete_callback = MagicMock(
            side_effect=remove_scan_complete_callback
        )
        cont.add_connect_callback = MagicMock(side_effect=add_connect_callback)
        cont.remove_connect_callback = MagicMock(side_effect=remove_connect_callback)

        def _active_module_addresses() -> set[int]:
            addresses = set(cont.get_modules().keys())
            for getter in (
                cont.get_all_binary_sensor,
                cont.get_all_button,
                cont.get_all_switch,
                cont.get_all_climate,
                cont.get_all_select,
                cont.get_all_sensor,
                cont.get_all_light,
                cont.get_all_led_pwm_light,
                cont.get_all_edge_lit,
                cont.get_all_led,
                cont.get_all_cover,
            ):
                for channel in getter.return_value:
                    addresses.add(channel.get_module_address())
            return addresses

        async def start() -> None:
            await asyncio.sleep(0)
            for callback in cont._scan_complete_callbacks:
                await callback(_active_module_addresses())

        cont.start = AsyncMock(side_effect=start)
        yield controller


@pytest.fixture
def mock_module_no_subdevices(
    mock_relay: AsyncMock,
) -> AsyncMock:
    """Mock a velbus module."""
    module = AsyncMock(spec=Module)
    module.get_type_name.return_value = "VMB4RYLD"
    module.get_addresses.return_value = [1, 2, 3, 4]
    module.get_name.return_value = "BedRoom"
    module.get_serial.return_value = "a1b2c3d4e5f6"
    module.get_sw_version.return_value = "1.0.0"
    module.is_loaded.return_value = True
    module.get_channels.return_value = {}
    return module


@pytest.fixture
def mock_module_subdevices() -> AsyncMock:
    """Mock a velbus module."""
    module = AsyncMock(spec=Module)
    module.get_type_name.return_value = "VMB2BLE"
    module.get_type.return_value = "123"
    module.get_addresses.return_value = [88]
    module.get_name.return_value = "Kitchen"
    module.get_serial.return_value = "a1b2c3d4e5f6"
    module.get_sw_version.return_value = "2.0.0"
    module.is_loaded.return_value = True
    module.get_channels.return_value = {}
    return module


@pytest.fixture
def mock_button() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Button)
    channel.get_categories.return_value = ["binary_sensor", "led", "button"]
    channel.get_name.return_value = "ButtonOn"
    channel.get_module_address.return_value = 1
    channel.get_channel_number.return_value = 1
    channel.get_module_type_name.return_value = "VMB4RYLD"
    channel.get_module_type.return_value = 99
    channel.get_full_name.return_value = "Bedroom kid 1"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = False
    channel.is_closed.return_value = True
    channel.is_long_pressed.return_value = False
    channel.get_channel_info.return_value = {"long": False}
    channel.is_on.return_value = False
    return channel


@pytest.fixture
def mock_temperature() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Temperature)
    channel.get_categories.return_value = ["sensor", "climate"]
    channel.get_name.return_value = "Temperature"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 3
    channel.get_module_type_name.return_value = "VMB4GPO"
    channel.get_full_name.return_value = "Living room"
    channel.get_module_sw_version.return_value = "3.0.0"
    channel.get_module_serial.return_value = "asdfghjk"
    channel.get_module_type.return_value = 1
    channel.is_sub_device.return_value = True
    channel.is_counter_channel.return_value = False
    channel.get_class.return_value = "temperature"
    channel.get_unit.return_value = "°C"
    channel.get_state.return_value = 20.0
    channel.get_temp_settings.return_value = None
    channel.is_temperature.return_value = True
    channel.get_max.return_value = 30.0
    channel.get_min.return_value = 10.0
    channel.get_climate_target.return_value = 21.0
    channel.get_climate_preset.return_value = 1
    channel.get_climate_mode.return_value = "day"
    channel.get_cool_mode.return_value = "heat"
    channel.get_sensor_types.return_value = ["temperature"]
    return channel


@pytest.fixture
def mock_relay() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Relay)
    channel.get_categories.return_value = ["switch"]
    channel.get_name.return_value = "RelayName"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 55
    channel.get_module_type_name.return_value = "VMB4RYNO"
    channel.get_full_name.return_value = "Living room"
    channel.get_module_sw_version.return_value = "1.0.1"
    channel.get_module_serial.return_value = "qwerty123"
    channel.get_module_type.return_value = 2
    channel.is_sub_device.return_value = True
    channel.is_on.return_value = True
    _mock_force_inhibit_params(channel)
    return channel


@pytest.fixture
def mock_select() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=SelectedProgram)
    channel.get_categories.return_value = ["select"]
    channel.get_name.return_value = "select"
    channel.get_property_key.return_value = "SelectedProgram"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 33
    channel.get_module_type_name.return_value = "VMB4RYNO"
    channel.get_module_type.return_value = 3
    channel.get_full_name.return_value = "Kitchen"
    channel.get_module_sw_version.return_value = "1.1.1"
    channel.get_module_serial.return_value = "qwerty1234567"
    channel.is_sub_device.return_value = False
    channel.get_options.return_value = ["none", "summer", "winter", "holiday"]
    channel.get_selected_program.return_value = "winter"
    return channel


@pytest.fixture
def mock_buttoncounter() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=ButtonCounter)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "ButtonCounter"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 2
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 4
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = True
    channel.is_counter_channel.return_value = True
    channel.is_temperature.return_value = False
    channel.get_state.return_value = 100
    channel.get_unit.return_value = "W"
    channel.is_gas.return_value = False
    channel.is_water.return_value = False
    channel.is_electricity.return_value = True
    channel.get_counter_state.return_value = 100
    type(channel).energy = PropertyMock(return_value=100.0)
    channel.get_counter_unit.return_value = "kWh"
    channel.get_sensor_types.return_value = ["power", "energy"]
    return channel


@pytest.fixture
def mock_gascounter() -> AsyncMock:
    """Mock a VMB7IN gas counter channel (m³)."""
    channel = AsyncMock(spec=ButtonCounter)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "GasCounter"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 5
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 4
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = True
    channel.is_counter_channel.return_value = True
    channel.is_temperature.return_value = False
    channel.is_gas.return_value = True
    channel.is_water.return_value = False
    channel.is_electricity.return_value = False
    channel.get_state.return_value = 5.0
    channel.get_unit.return_value = "m3"
    channel.get_counter_state.return_value = 1234.0
    channel.get_counter_total.return_value = 1234.0
    # A gas counter does not expose energy (kWh); energy is only valid for kWh.
    type(channel).energy = PropertyMock(return_value=None)
    channel.get_counter_unit.return_value = "m³/h"
    channel.get_sensor_types.return_value = ["flow", "gas"]
    return channel


@pytest.fixture
def mock_watercounter() -> AsyncMock:
    """Mock a VMB7IN water counter channel (L)."""
    channel = AsyncMock(spec=ButtonCounter)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "WaterCounter"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 4
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 4
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = True
    channel.is_counter_channel.return_value = True
    channel.is_temperature.return_value = False
    channel.is_gas.return_value = False
    channel.is_water.return_value = True
    channel.is_electricity.return_value = False
    channel.get_state.return_value = 2.5
    channel.get_unit.return_value = "L"
    channel.get_counter_state.return_value = 5678.0
    channel.get_counter_total.return_value = 5678.0
    type(channel).energy = PropertyMock(return_value=None)
    channel.get_counter_unit.return_value = "L/h"
    channel.get_sensor_types.return_value = ["flow", "water"]
    return channel


@pytest.fixture
def mock_sensornumber() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=SensorNumber)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "SensorNumber"
    channel.get_module_address.return_value = 2
    channel.get_channel_number.return_value = 3
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 8
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = False
    channel.is_counter_channel.return_value = False
    channel.is_temperature.return_value = False
    channel.get_unit.return_value = "m"
    channel.get_state.return_value = 10
    channel.get_sensor_types.return_value = ["measurement"]
    return channel


def _mock_psu_property(
    spec: type,
    *,
    name: str,
    property_key: str,
    sensor_types: list[str],
    state: float,
    module_address: int = 77,
) -> AsyncMock:
    """Build a PSU module property mock used by sensor platform tests."""
    channel = AsyncMock(spec=spec)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = name
    channel.get_property_key.return_value = property_key
    channel.get_module_address.return_value = module_address
    channel.get_channel_number.return_value = 0
    channel.get_module_type_name.return_value = "VMBPSU"
    channel.get_module_type.return_value = 11
    channel.get_full_name.return_value = "Power supply"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "psu123456789"
    channel.is_sub_device.return_value = False
    channel.is_counter_channel.return_value = False
    channel.is_temperature.return_value = False
    channel.get_state.return_value = state
    channel.get_sensor_types.return_value = sensor_types
    return channel


@pytest.fixture
def mock_psu_power() -> AsyncMock:
    """Mock a PSU power property (non-counter power reading)."""
    return _mock_psu_property(
        PSUPower,
        name="PSUPower",
        property_key="PSUPower",
        sensor_types=["power"],
        state=1200.0,
    )


@pytest.fixture
def mock_psu_voltage() -> AsyncMock:
    """Mock a PSU voltage property."""
    return _mock_psu_property(
        PSUVoltage,
        name="PSUVoltage",
        property_key="PSUVoltage",
        sensor_types=["voltage"],
        state=230.0,
    )


@pytest.fixture
def mock_psu_current() -> AsyncMock:
    """Mock a PSU current property."""
    return _mock_psu_property(
        PSUCurrent,
        name="PSUCurrent",
        property_key="PSUCurrent",
        sensor_types=["current"],
        state=5.2,
    )


@pytest.fixture
def mock_psu_load() -> AsyncMock:
    """Mock a PSU load property."""
    return _mock_psu_property(
        PSULoad,
        name="PSULoad",
        property_key="PSULoad",
        sensor_types=["load"],
        state=42.0,
    )


@pytest.fixture
def mock_lightsensor() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=LightValue)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "LightSensor"
    channel.get_property_key.return_value = "light_value"
    channel.get_module_address.return_value = 2
    # Properties always report channel number 0 (Property.get_channel_number)
    channel.get_channel_number.return_value = 0
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 8
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = False
    channel.is_counter_channel.return_value = False
    channel.is_temperature.return_value = False
    channel.get_unit.return_value = "lx"
    channel.get_state.return_value = 250
    channel.get_sensor_types.return_value = ["illuminance"]
    return channel


@pytest.fixture
def mock_bus_error() -> AsyncMock:
    """Mock a Velbus bus error counter property."""
    channel = AsyncMock(spec=BusErrorTx)
    channel.get_categories.return_value = ["sensor"]
    channel.get_name.return_value = "Bus error transmit"
    channel.get_property_key.return_value = "BusErrorTx"
    channel.get_module_address.return_value = 2
    channel.get_channel_number.return_value = 0
    channel.get_module_type_name.return_value = "VMB7IN"
    channel.get_module_type.return_value = 8
    channel.get_full_name.return_value = "Input"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6"
    channel.is_sub_device.return_value = False
    channel.get_state.return_value = 12.0
    channel.get_sensor_types.return_value = ["bus_error"]
    return channel


@pytest.fixture
def mock_dimmer() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Dimmer)
    channel.get_categories.return_value = ["light"]
    channel.get_name.return_value = "Dimmer"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 10
    channel.get_module_type_name.return_value = "VMBDN1"
    channel.get_module_type.return_value = 9
    channel.get_full_name.return_value = "Dimmer full name"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.get_module_serial.return_value = "a1b2c3d4e5f6g7"
    channel.is_sub_device.return_value = True
    channel.is_on.return_value = False
    channel.get_dimmer_state.return_value = 33
    _mock_force_inhibit_params(channel)
    return channel


@pytest.fixture
def mock_edge_ambient() -> MagicMock:
    """Mock an ambient edge-lit property."""
    item = MagicMock(spec=EdgeLitAmbient)
    item.get_module_serial.return_value = "a1b2c3d4e5f6"
    item.get_module_address.return_value = 2
    item.get_module_type_name.return_value = "VMB7IN"
    item.get_module_type.return_value = 8
    item.get_full_name.return_value = "Input"
    item.get_module_sw_version.return_value = "1.0.0"
    item.get_property_key.return_value = "EdgeLitAmbient_left"
    item._edge_lit = "left"
    item.is_sub_device.return_value = False
    item.is_on.return_value = True
    item.get_brightness.return_value = 200
    item.get_rgb.return_value = (10, 20, 30)
    item.get_name.return_value = "Ambient edge left"
    item.apply_rgb = AsyncMock()
    item.is_connected.return_value = True
    return item


@pytest.fixture
def mock_edge_feedback() -> MagicMock:
    """Mock an edge-lit feedback channel."""
    item = MagicMock(spec=EdgeLitFeedbackSteady)
    item.get_module_serial.return_value = "999"
    item.get_module_address.return_value = 10
    item.get_property_key.return_value = "edge_feedback_steady_1"
    item.get_channel_number.return_value = 1
    item.is_sub_device.return_value = False
    item.is_on.return_value = False
    item.get_brightness.return_value = 0
    item.get_rgb.return_value = (0, 0, 0)
    item.get_name.return_value = "Feedback steady button 1"
    item.get_module_type_name.return_value = "VMBEL1"
    item.get_module_type.return_value = 0x34
    item.get_full_name.return_value = "Panel"
    item.get_module_sw_version.return_value = "2020.1"
    item.apply_rgb = AsyncMock()
    return item


def _mock_led_pwm_module() -> MagicMock:
    """Module stub shared by LED PWM channel fixtures."""
    module = MagicMock()
    module.manager_transport_active.return_value = True
    module.apply_manager_command_effect = AsyncMock()
    module.get_serial.return_value = "a1b2c3d4e5f6g7"
    module.get_address.return_value = 88
    module.get_name.return_value = "Kitchen"
    module.get_type_name.return_value = "VMB2BLE"
    module.get_type.return_value = "123"
    module.get_sw_version.return_value = "2.0.0"
    return module


@pytest.fixture
def mock_led_pwm_rgbw() -> LedPwmRgbw:
    """VMB4LEDPWM RGBW channel with live colour helpers."""
    channel = LedPwmRgbw(
        _mock_led_pwm_module(),
        6,
        "RGBW",
        AsyncMock(),
        88,
        bus_channel=1,
    )
    channel._red, channel._green, channel._blue, channel._white = 10, 20, 30, 40
    channel._is_on = True
    return channel


@pytest.fixture
def mock_led_pwm_rgb() -> LedPwmRgb:
    """VMB4LEDPWM RGB channel with live colour helpers."""
    channel = LedPwmRgb(
        _mock_led_pwm_module(),
        6,
        "RGB",
        AsyncMock(),
        88,
        bus_channel=1,
    )
    channel._red, channel._green, channel._blue = 10, 20, 30
    channel._is_on = True
    return channel


@pytest.fixture
def mock_cover() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Blind)
    channel.get_categories.return_value = ["cover"]
    channel.get_name.return_value = "CoverName"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 9
    channel.get_module_type_name.return_value = "VMB2BLE"
    channel.get_module_type.return_value = 10
    channel.get_full_name.return_value = "Basement"
    channel.get_module_sw_version.return_value = "1.0.1"
    channel.get_module_serial.return_value = "1234"
    channel.is_sub_device.return_value = True
    channel.support_position.return_value = True
    channel.get_position.return_value = 50
    channel.is_closed.return_value = False
    channel.is_open.return_value = True
    channel.is_opening.return_value = False
    channel.is_closing.return_value = False
    _mock_force_inhibit_params(
        channel, forced_on_key="forced_up", forced_off_key="forced_down"
    )
    return channel


@pytest.fixture
def mock_cover_no_position() -> AsyncMock:
    """Mock a successful velbus channel."""
    channel = AsyncMock(spec=Blind)
    channel.get_categories.return_value = ["cover"]
    channel.get_name.return_value = "CoverNameNoPos"
    channel.get_module_address.return_value = 88
    channel.get_channel_number.return_value = 11
    channel.get_module_type_name.return_value = "VMB2BLE"
    channel.get_module_type.return_value = 10
    channel.get_full_name.return_value = "Basement"
    channel.get_module_sw_version.return_value = "1.0.1"
    channel.get_module_serial.return_value = "12345"
    channel.is_sub_device.return_value = True
    channel.support_position.return_value = False
    channel.get_position.return_value = None
    channel.is_closed.return_value = False
    channel.is_open.return_value = True
    channel.is_opening.return_value = True
    channel.is_closing.return_value = True
    _mock_force_inhibit_params(
        channel, forced_on_key="forced_up", forced_off_key="forced_down"
    )
    return channel


@pytest.fixture(name="config_entry")
async def mock_config_entry(
    hass: HomeAssistant,
    controller: AsyncMock,
) -> VelbusConfigEntry:
    """Create and register mock config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: PORT_TCP, CONF_NAME: "velbus home"},
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(name="mock_vlp_file")
def mock_vlp_content():
    """Mock vlp file content."""
    return b"""<?xml version="1.0" encoding="utf-8"?>
<Project>
  <Settings>
    <Name></Name>
    <Comments></Comments>
    <DateModified>21/03/2025 12:30:06</DateModified>
    <Version>11.6.4.0</Version>
  </Settings>
  <Preferences>
    <MasterClock>
      <IgnoreMultipleClocks>0</IgnoreMultipleClocks>
      <IgnoreNoSignumClock>0</IgnoreNoSignumClock>
      <IgnoreNoMasterClock>0</IgnoreNoMasterClock>
    </MasterClock>
  </Preferences>
  <Customer>
    <Name></Name>
    <Address></Address>
    <City></City>
    <Zip></Zip>
    <Phone></Phone>
    <Fax></Fax>
    <Email></Email>
    <Email2></Email2>
    <Country></Country>
  </Customer>
  <Installer>
    <Name></Name>
    <Address></Address>
    <City></City>
    <Zip></Zip>
    <Phone></Phone>
    <Fax></Fax>
    <Email></Email>
    <Email2></Email2>
    <Country></Country>
  </Installer>
  <Connection>
    <NetworkHost>192.168.88.9</NetworkHost>
    <NetworkPort>27015</NetworkPort>
    <NetworkHostname>7b95834e</NetworkHostname>
    <NetworkSsl>True</NetworkSsl>
    <NetworkPassword></NetworkPassword>
    <NetworkRequireAuth>False</NetworkRequireAuth>
  </Connection>
  <Modules>
    <Module build="2235" address="FE" type="VMBSIG"
      serial="34DF" locked="0" layer="0" terminator="0">
      <Caption>VMBSIG</Caption>
      <Remark></Remark>
      <Memory>564D42534947FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0300010001000101FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF</Memory>
      <Snapshot>564D42534947FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF030001000100010100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000</Snapshot>
      <SnapshotVerification>FFFFFFFFFFFFFFFFFF0000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000</SnapshotVerification>
    </Module>
    <Module build="2423" address="CE" type="VMB4LEDPWM-20"
      serial="BD30" locked="0" layer="0" terminator="0">
      <Caption>VMB4LEDPWM-20</Caption>
      <Remark></Remark>
      <Memory>4368616E6E656C2031FFFFFFFFFFFFFF4368616E6E656C2032FFFFFFFFFFFFFF4368616E6E656C2033FFFFFFFFFFFFFF4368616E6E656C2034FFFFFFFFFFFFFF000000750700160008001700082AF5ECE3E7DDDFDEE5E8F2FD071115181818171A1A1A150E02FFFF1027171A1C151B181A17171209FEF2EAE2E0DCE1DEE4EAF5010DFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000564D42344C454450574D2D3230FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFFFFFFFFFF</Memory>
      <Snapshot>4368616E6E656C2031FFFFFFFFFFFFFF4368616E6E656C2032FFFFFFFFFFFFFF4368616E6E656C2033FFFFFFFFFFFFFF4368616E6E656C2034FFFFFFFFFFFFFF000000750700160008001700082AF5ECE3E7DDDFDEE5E8F2FD071115181818171A1A1A150E02FFFF1027171A1C151B181A17171209FEF2EAE2E0DCE1DEE4EAF5010DFFFFFFFFFFFFFFFFFFFF000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000564D42344C454450574D2D3230FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFF0601FE873FFFFFFFFF7FFFFFFFFFBFFFFFFFFFFEFFFFFFFFBFFFFFFFFF7FFFFFFFFF3FFFFFFFFF00FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000FFFFFFFFFFFFFFFF</Snapshot>
      <SnapshotVerification>FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF0000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000F00000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF</SnapshotVerification>
    </Module>
  </Modules>
  <Layers/>
  <EnergyMonitoring>
    <Counters/>
    <Consumers/>
    <Functions/>
    <Settings>
      <AutoMaxConsumption>True</AutoMaxConsumption>
      <MaxConsumption>0</MaxConsumption>
      <MinInjection>0</MinInjection>
      <IdleConsumption>0</IdleConsumption>
    </Settings>
  </EnergyMonitoring>
</Project>"""
