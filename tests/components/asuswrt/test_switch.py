"""Tests for the AsusWrt switch platform."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from asusrouter import AsusRouterError
from asusrouter.modules.led import ARLedAction, ARLedField, ARLedSource
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.asuswrt.const import DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .common import ASUSWRT_BASE, CONFIG_DATA_HTTP, CONFIG_DATA_TELNET, ROUTER_MAC_ADDR

ENTITY_ID = "switch.myrouter_asuswrt_com_led"


async def _setup_entry(hass: HomeAssistant, data: dict) -> MockConfigEntry:
    """Set up the integration with only the switch platform."""
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=ROUTER_MAC_ADDR)
    entry.add_to_hass(hass)
    with patch(f"{ASUSWRT_BASE}.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _led_data(connect_http: MagicMock, led_data: dict | Exception) -> None:
    """Make the router return other LED data."""
    fetch_data = connect_http.return_value.async_fetch_data.side_effect

    def side_effect(source: ARLedSource, *args, **kwargs):
        if not isinstance(source, ARLedSource):
            return fetch_data(source, *args, **kwargs)
        if isinstance(led_data, Exception):
            raise led_data
        return {source: led_data}

    connect_http.return_value.async_fetch_data.side_effect = side_effect


@pytest.mark.usefixtures("connect_http_led")
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the switch entities."""
    entry = await _setup_entry(hass, CONFIG_DATA_HTTP)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(CONFIG_DATA_HTTP, id="http_no_led"),
        pytest.param(CONFIG_DATA_TELNET, id="legacy"),
    ],
)
@pytest.mark.usefixtures("connect_http", "connect_legacy")
async def test_no_entities(hass: HomeAssistant, data: dict) -> None:
    """Test no LED switch is created when the router has no LED control."""
    await _setup_entry(hass, data)

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == []


@pytest.mark.parametrize(
    ("service", "led_state"),
    [
        pytest.param(SwitchService.TURN_ON, True, id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, False, id="turn_off"),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    connect_http_led: MagicMock,
    service: str,
    led_state: bool,
) -> None:
    """Test turning the LEDs on and off."""
    await _setup_entry(hass, CONFIG_DATA_HTTP)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    connect_http_led.return_value.async_run_action.assert_called_once_with(
        ARLedAction(state=led_state)
    )


@pytest.mark.parametrize(
    "run_action",
    [
        pytest.param({"side_effect": AsusRouterError}, id="error"),
        pytest.param({"return_value": False}, id="rejected"),
    ],
)
async def test_turn_on_fails(
    hass: HomeAssistant, connect_http_led: MagicMock, run_action: dict
) -> None:
    """Test a failed LED change raises an error."""
    await _setup_entry(hass, CONFIG_DATA_HTTP)
    connect_http_led.return_value.async_run_action.configure_mock(**run_action)

    with pytest.raises(
        HomeAssistantError, match="Failed to change the LED state of the router"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("led_data", "expected_state"),
    [
        pytest.param({ARLedField.STATE: False}, STATE_OFF, id="off"),
        pytest.param({ARLedField.STATE: None}, STATE_UNKNOWN, id="unknown"),
        pytest.param(AsusRouterError(), STATE_UNAVAILABLE, id="error"),
    ],
)
async def test_state_update(
    hass: HomeAssistant,
    connect_http_led: MagicMock,
    freezer: FrozenDateTimeFactory,
    led_data: dict | Exception,
    expected_state: str,
) -> None:
    """Test the switch follows the LED state of the router."""
    await _setup_entry(hass, CONFIG_DATA_HTTP)
    _led_data(connect_http_led, led_data)

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == expected_state
