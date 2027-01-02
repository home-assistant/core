"""Tests for the La Marzocco water heater."""

from unittest.mock import MagicMock, patch

from pylamarzocco.const import MachineMode, ModelName, WidgetType
from pylamarzocco.exceptions import RequestNotSuccessful
from pylamarzocco.models import BluetoothMachineTelemetry
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.water_heater import (
    DOMAIN as WATER_HEATER_DOMAIN,
    STATE_ECO,
    STATE_ELECTRIC,
    WaterHeaterService,
    WaterHeaterServiceArgument,
    WaterHeaterStateAttribute,
)
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import async_init_integration

ENTITY_ID = "water_heater.gs012345_coffee_boiler"
STEAM_ENTITY_ID = "water_heater.gs012345_steam_boiler"

pytestmark = pytest.mark.usefixtures(
    "mock_websocket_terminated", "mock_ble_device_from_address"
)


async def test_water_heater(
    hass: HomeAssistant,
    mock_config_entry_bluetooth: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the La Marzocco water heater."""
    with patch(
        "homeassistant.components.lamarzocco.PLATFORMS", [Platform.WATER_HEATER]
    ):
        await async_init_integration(hass, mock_config_entry_bluetooth)
    await snapshot_platform(
        hass, entity_registry, snapshot, mock_config_entry_bluetooth.entry_id
    )


async def test_no_water_heater_without_bluetooth(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the water heater is not created without Bluetooth."""
    await async_init_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize(
    "device_fixture", [ModelName.LINEA_MICRA, ModelName.LINEA_MINI]
)
async def test_no_steam_water_heater_without_steam_temperature(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
) -> None:
    """Test the steam boiler is only created for machines with a steam temperature."""
    await async_init_integration(hass, mock_config_entry_bluetooth)

    serial_number = mock_lamarzocco.serial_number.lower()
    assert hass.states.get(f"water_heater.{serial_number}_coffee_boiler")
    assert hass.states.get(f"water_heater.{serial_number}_steam_boiler") is None


async def test_water_heater_bluetooth_disconnected(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
) -> None:
    """Test the water heater stays available without a current temperature."""
    await async_init_integration(hass, mock_config_entry_bluetooth)
    connection_callback = (
        mock_lamarzocco.register_bluetooth_connection_callback.call_args.args[0]
    )

    # the library clears the telemetry when the connection drops
    mock_lamarzocco.bluetooth_connected = False
    mock_lamarzocco.bluetooth_telemetry = BluetoothMachineTelemetry()
    connection_callback(False)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == STATE_ELECTRIC
    assert state.attributes[WaterHeaterStateAttribute.CURRENT_TEMPERATURE] is None
    assert state.attributes[WaterHeaterStateAttribute.TARGET_TEMPERATURE] == 95


@pytest.mark.parametrize(
    ("machine_mode", "operation"),
    [
        pytest.param(MachineMode.BREWING_MODE, STATE_ELECTRIC, id="brewing"),
        pytest.param(MachineMode.ECO_MODE, STATE_ECO, id="eco"),
        pytest.param(MachineMode.STANDBY, STATE_OFF, id="standby"),
    ],
)
async def test_water_heater_operation(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    machine_mode: MachineMode,
    operation: str,
) -> None:
    """Test the operation follows the machine mode."""
    mock_lamarzocco.dashboard.config[WidgetType.CM_MACHINE_STATUS].mode = machine_mode
    await async_init_integration(hass, mock_config_entry_bluetooth)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == operation


async def test_steam_water_heater_disabled(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
) -> None:
    """Test the steam boiler is off while it is disabled."""
    mock_lamarzocco.dashboard.config[
        WidgetType.CM_STEAM_BOILER_TEMPERATURE
    ].enabled = False
    await async_init_integration(hass, mock_config_entry_bluetooth)

    assert (state := hass.states.get(STEAM_ENTITY_ID))
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "telemetry"),
    [
        pytest.param(
            ENTITY_ID,
            BluetoothMachineTelemetry(coffee_boiler_temperature=93.4),
            id="coffee",
        ),
        pytest.param(
            STEAM_ENTITY_ID,
            BluetoothMachineTelemetry(steam_boiler_temperature=93.4),
            id="steam",
        ),
    ],
)
async def test_water_heater_current_temperature(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    entity_id: str,
    telemetry: BluetoothMachineTelemetry,
) -> None:
    """Test the current temperature follows the Bluetooth telemetry."""
    await async_init_integration(hass, mock_config_entry_bluetooth)
    _, telemetry_callback = (
        mock_lamarzocco.connect_bluetooth_shot_counter.call_args.args
    )

    mock_lamarzocco.bluetooth_telemetry = telemetry
    telemetry_callback(telemetry)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[WaterHeaterStateAttribute.CURRENT_TEMPERATURE] == 93.4


@pytest.mark.parametrize(
    ("entity_id", "temperature", "setter"),
    [
        pytest.param(ENTITY_ID, 94, "set_coffee_target_temperature", id="coffee"),
        pytest.param(STEAM_ENTITY_ID, 128, "set_steam_target_temperature", id="steam"),
    ],
)
async def test_set_temperature(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    entity_id: str,
    temperature: float,
    setter: str,
) -> None:
    """Test setting the boiler target temperature."""
    await async_init_integration(hass, mock_config_entry_bluetooth)

    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        WaterHeaterService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            WaterHeaterServiceArgument.TEMPERATURE: temperature,
        },
        blocking=True,
    )

    getattr(mock_lamarzocco, setter).assert_called_once_with(temperature=temperature)


@pytest.mark.parametrize(
    ("entity_id", "temperature", "message"),
    [
        pytest.param(
            ENTITY_ID,
            79.9,
            "The target temperature 79.9 is outside the allowed range of 80 to 110",
            id="coffee_below",
        ),
        pytest.param(
            ENTITY_ID,
            110.1,
            "The target temperature 110.1 is outside the allowed range of 80 to 110",
            id="coffee_above",
        ),
        pytest.param(
            STEAM_ENTITY_ID,
            140.1,
            "The target temperature 140.1 is outside the allowed range of 95 to 140",
            id="steam_above",
        ),
    ],
)
async def test_set_temperature_out_of_range(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    entity_id: str,
    temperature: float,
    message: str,
) -> None:
    """Test a target temperature outside the boiler limits is rejected."""
    await async_init_integration(hass, mock_config_entry_bluetooth)

    with pytest.raises(ServiceValidationError, match=message):
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            WaterHeaterService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: entity_id,
                WaterHeaterServiceArgument.TEMPERATURE: temperature,
            },
            blocking=True,
        )

    mock_lamarzocco.set_coffee_target_temperature.assert_not_called()
    mock_lamarzocco.set_steam_target_temperature.assert_not_called()


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(RequestNotSuccessful(""), id="exception"),
        # the library returns False when neither Bluetooth nor the cloud succeeded
        pytest.param(False, id="unsuccessful"),
    ],
)
async def test_set_temperature_error(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    result: Exception | bool,
) -> None:
    """Test an error while setting the target temperature."""
    await async_init_integration(hass, mock_config_entry_bluetooth)
    mock_lamarzocco.set_coffee_target_temperature.side_effect = [result]

    with pytest.raises(
        HomeAssistantError,
        match="Error while setting the target temperature to 94",
    ):
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            WaterHeaterService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                WaterHeaterServiceArgument.TEMPERATURE: 94,
            },
            blocking=True,
        )
