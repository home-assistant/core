"""Test the SMA switch platform."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pysma import ModbusControl, SmaReadException, SmaWriteException
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sma.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import MOCK_DEVICE, MOCK_MODBUS_OPTIONS, MOCK_USER_INPUT, setup_integration

SWITCH_ENTITY_ID = "switch.sma_device_name_inverter_enabled"


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry with Modbus enabled."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_DEVICE.name,
        unique_id=str(MOCK_DEVICE.serial),
        data=MOCK_USER_INPUT,
        options=MOCK_MODBUS_OPTIONS,
        minor_version=2,
        entry_id="sma_entry_123",
    )


@pytest.fixture(autouse=True)
def _mock_inverter_enabled_supported(mock_sma_modbus: MagicMock) -> None:
    """Expose the inverter_enabled control as supported by default."""
    mock_sma_modbus.get_control_schema.return_value = (0, 1)
    mock_sma_modbus.get_control.return_value = 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_sma_client: Generator,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all switch entities."""
    with patch(
        "homeassistant.components.sma.PLATFORMS",
        [Platform.SWITCH],
    ):
        await setup_integration(hass, mock_config_entry)
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


async def test_not_supported(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the switch is not created when the control is not supported."""
    mock_sma_modbus.get_control_schema.return_value = None

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(SWITCH_ENTITY_ID) is None


async def test_no_switch_without_modbus(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
) -> None:
    """Test the switch is not created when Modbus is not enabled."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(MOCK_DEVICE.serial),
        data=MOCK_USER_INPUT,
        minor_version=2,
    )

    await setup_integration(hass, entry)

    assert hass.states.get(SWITCH_ENTITY_ID) is None
    mock_sma_modbus.connect.assert_not_called()


@pytest.mark.parametrize(
    ("initial_value", "service_call", "control_value", "state"),
    [
        pytest.param(0, SERVICE_TURN_ON, 1, STATE_ON, id="turn_on"),
        pytest.param(1, SERVICE_TURN_OFF, 0, STATE_OFF, id="turn_off"),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
    mock_config_entry: MockConfigEntry,
    initial_value: int,
    service_call: str,
    control_value: int,
    state: str,
) -> None:
    """Test turning the switch on and off."""
    mock_sma_modbus.get_control.return_value = initial_value
    await setup_integration(hass, mock_config_entry)
    mock_sma_modbus.get_control.return_value = control_value

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service_call,
        {"entity_id": SWITCH_ENTITY_ID},
        blocking=True,
    )

    mock_sma_modbus.set_control.assert_called_once_with(
        ModbusControl.INVERTER_ENABLED, control_value
    )
    assert hass.states.get(SWITCH_ENTITY_ID).state == state


@pytest.mark.parametrize("service_call", [SERVICE_TURN_ON, SERVICE_TURN_OFF])
async def test_turn_on_off_write_failed(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
    mock_config_entry: MockConfigEntry,
    service_call: str,
) -> None:
    """Test switch actions raise a HomeAssistantError when the Modbus write fails."""
    await setup_integration(hass, mock_config_entry)

    mock_sma_modbus.set_control.side_effect = SmaWriteException("boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service_call,
            {"entity_id": SWITCH_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("initial_value", "control_value", "state"),
    [
        pytest.param(0.0, 1.0, STATE_ON, id="connected"),
        pytest.param(1.0, 0.0, STATE_OFF, id="disconnected"),
    ],
)
async def test_state_follows_control(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    initial_value: float,
    control_value: float,
    state: str,
) -> None:
    """Test the switch state follows the Modbus control value on each poll."""
    mock_sma_modbus.get_control.return_value = initial_value
    await setup_integration(hass, mock_config_entry)

    mock_sma_modbus.get_control.return_value = control_value
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert hass.states.get(SWITCH_ENTITY_ID).state == state


async def test_unavailable_when_control_unreadable(
    hass: HomeAssistant,
    mock_sma_client: MagicMock,
    mock_sma_modbus: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the switch is unavailable when the control cannot be read."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_ON

    mock_sma_modbus.get_control.side_effect = SmaReadException("boom")
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_UNAVAILABLE
