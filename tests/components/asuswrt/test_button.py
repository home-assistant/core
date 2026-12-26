"""Tests for the AsusWrt button platform."""

from unittest.mock import MagicMock, patch

from asusrouter import AsusRouterError
from asusrouter.modules.common.command import ARService
from asusrouter.modules.service import ARServiceAction
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.asuswrt.const import DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .common import ASUSWRT_BASE, CONFIG_DATA_HTTP, CONFIG_DATA_TELNET, ROUTER_MAC_ADDR

ENTITY_ID = "button.myrouter_asuswrt_com_restart"


async def _setup_entry(hass: HomeAssistant, data: dict) -> MockConfigEntry:
    """Set up the integration with only the button platform."""
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=ROUTER_MAC_ADDR)
    entry.add_to_hass(hass)
    with patch(f"{ASUSWRT_BASE}.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("connect_http")
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the button entities."""
    entry = await _setup_entry(hass, CONFIG_DATA_HTTP)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("connect_legacy")
async def test_no_entities_legacy(hass: HomeAssistant) -> None:
    """Test the legacy backend creates no buttons."""
    await _setup_entry(hass, CONFIG_DATA_TELNET)

    assert hass.states.async_entity_ids(BUTTON_DOMAIN) == []


async def test_press(hass: HomeAssistant, connect_http: MagicMock) -> None:
    """Test pressing the button reboots the router."""
    await _setup_entry(hass, CONFIG_DATA_HTTP)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    connect_http.return_value.async_run_action.assert_called_once_with(
        ARServiceAction(ARService.REBOOT)
    )


@pytest.mark.parametrize(
    "run_action",
    [
        pytest.param({"side_effect": AsusRouterError}, id="error"),
        pytest.param({"return_value": False}, id="rejected"),
    ],
)
async def test_press_fails(
    hass: HomeAssistant, connect_http: MagicMock, run_action: dict
) -> None:
    """Test a failed reboot raises an error."""
    await _setup_entry(hass, CONFIG_DATA_HTTP)
    connect_http.return_value.async_run_action.configure_mock(**run_action)

    with pytest.raises(HomeAssistantError, match="Failed to reboot the router"):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
