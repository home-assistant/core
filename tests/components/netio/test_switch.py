"""Tests for the Netio switch platform."""

from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from Netio.exceptions import CommunicationError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.netio.const import DOMAIN
from homeassistant.components.netio.coordinator import SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from . import setup_integration

ENTITY_OUTPUT_1 = "switch.powercable_output_1"


@pytest.mark.usefixtures("mock_netio")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the switch entities and their states."""
    with patch("homeassistant.components.netio.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "entity_id", "output_id", "action_name", "expected_state"),
    [
        pytest.param(
            SwitchService.TURN_OFF, ENTITY_OUTPUT_1, 1, "OFF", STATE_OFF, id="turn_off"
        ),
        pytest.param(
            SwitchService.TURN_ON,
            "switch.powercable_fridge",
            2,
            "ON",
            STATE_ON,
            id="turn_on",
        ),
    ],
)
async def test_switch_turn_on_off(
    hass: HomeAssistant,
    mock_netio: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    entity_id: str,
    output_id: int,
    action_name: str,
    expected_state: str,
) -> None:
    """Test turning a switch output on and off updates the entity state."""
    await setup_integration(hass, mock_config_entry)
    device = mock_netio.return_value

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    device.set_output.assert_called_once_with(
        output_id, getattr(mock_netio.ACTION, action_name)
    )
    # The state updates optimistically without waiting for the next poll
    assert hass.states.get(entity_id).state == expected_state


async def test_switch_optimistic_state_reconciled(
    hass: HomeAssistant,
    mock_netio: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the next poll corrects the optimistic state if the device disagrees."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_OUTPUT_1},
        blocking=True,
    )
    assert hass.states.get(ENTITY_OUTPUT_1).state == STATE_OFF

    # The device still reports the output as on at the next poll
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_OUTPUT_1).state == STATE_ON


async def test_switch_action_error(
    hass: HomeAssistant,
    mock_netio: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an error while setting an output raises HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)
    device = mock_netio.return_value
    device.set_output.side_effect = CommunicationError("failed")

    with pytest.raises(HomeAssistantError, match="Error setting output 1"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_OUTPUT_1},
            blocking=True,
        )


async def test_switch_unavailable(
    hass: HomeAssistant,
    mock_netio: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the switch becomes unavailable when the device cannot be reached."""
    await setup_integration(hass, mock_config_entry)
    device = mock_netio.return_value
    device.get_outputs.side_effect = CommunicationError("failed")

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_OUTPUT_1).state == STATE_UNAVAILABLE


async def test_legacy_yaml_creates_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the legacy YAML platform creates a deprecation repair issue."""
    with patch("homeassistant.components.netio.switch.Netio"):
        assert await async_setup_component(
            hass,
            SWITCH_DOMAIN,
            {
                SWITCH_DOMAIN: {
                    "platform": DOMAIN,
                    "host": "192.168.1.20",
                    "password": "legacy",
                    "outlets": {"1": "Lamp"},
                }
            },
        )
        await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")
