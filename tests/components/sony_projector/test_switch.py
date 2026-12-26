"""Tests for the Sony Projector switch."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sony_projector.const import DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_NAME,
    CONF_PLATFORM,
    CONF_SCAN_INTERVAL,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import TEST_HOST

ENTITY_ID = "switch.sony_projector"

YAML_CONFIG = {
    SWITCH_DOMAIN: [
        {
            CONF_PLATFORM: DOMAIN,
            CONF_HOST: TEST_HOST,
            CONF_NAME: "Living Room Projector",
        }
    ]
}


@pytest.mark.usefixtures("mock_projector")
async def test_yaml_import_keeps_entity_id(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test an imported YAML platform keeps its entity ID and raises one issue."""
    assert await async_setup_component(hass, SWITCH_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    assert (state := hass.states.get("switch.living_room_projector"))
    assert state.state == STATE_ON
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("mock_projector")
async def test_yaml_import_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test YAML left in place after the import still raises the issue."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, SWITCH_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize(
    "extra_config",
    [
        pytest.param({}, id="minimal"),
        pytest.param({CONF_SCAN_INTERVAL: 60}, id="scan_interval"),
    ],
)
async def test_yaml_import_failure(
    hass: HomeAssistant,
    mock_projector: MagicMock,
    issue_registry: ir.IssueRegistry,
    extra_config: dict[str, int],
) -> None:
    """Test each failed YAML import raises its own issue and creates no entry."""
    mock_projector.get_power.side_effect = ConnectionRefusedError
    hosts = [TEST_HOST, "192.0.2.11"]
    config = {
        SWITCH_DOMAIN: [
            YAML_CONFIG[SWITCH_DOMAIN][0] | extra_config | {CONF_HOST: host}
            for host in hosts
        ]
    }

    assert await async_setup_component(hass, SWITCH_DOMAIN, config)
    await hass.async_block_till_done()

    for host in hosts:
        assert (
            issue := issue_registry.async_get_issue(
                DOMAIN, f"deprecated_yaml_import_issue_cannot_connect_{host}"
            )
        )
        assert issue.severity is ir.IssueSeverity.ERROR
        assert issue.translation_placeholders["config"] == (
            f"switch:\n  platform: {DOMAIN}\n  host: {host}\n"
            "  name: Living Room Projector\n"
        )
    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    ("service", "power", "expected_state"),
    [
        pytest.param(SERVICE_TURN_ON, True, STATE_ON, id="turn_on"),
        pytest.param(SERVICE_TURN_OFF, False, STATE_OFF, id="turn_off"),
    ],
)
async def test_power_command(
    hass: HomeAssistant,
    mock_projector: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    power: bool,
    expected_state: str,
) -> None:
    """Test turning the projector on and off."""
    mock_projector.get_power.return_value = not power
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_projector.get_power.return_value = power
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )

    mock_projector.set_power.assert_called_once_with(power)
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == expected_state


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ConnectionRefusedError, id="refused"),
        pytest.param(Exception("Timeout while trying to send command"), id="bare"),
    ],
)
@pytest.mark.parametrize("service", [SERVICE_TURN_ON, SERVICE_TURN_OFF])
async def test_power_command_failure(
    hass: HomeAssistant,
    mock_projector: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    error: Exception | type[Exception],
) -> None:
    """Test a failed power command raises a translated error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_projector.set_power.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "set_power_failed"
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == STATE_ON
