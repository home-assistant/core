"""Tests for the SMLIGHT switch platform."""

from collections.abc import Callable
from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pysmlight import SettingsEvent
from pysmlight.const import Settings
from pysmlight.exceptions import SmlightConnectionError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.smlight.const import SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import setup_integration

pytestmark = [
    pytest.mark.usefixtures(
        "mock_smlight_client",
    )
]


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms, which should be loaded during the test."""
    return [Platform.SWITCH]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setup of SMLIGHT switches."""
    entry = await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_disabled_by_default_switch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test vpn enabled switch is disabled by default ."""
    await setup_integration(hass, mock_config_entry)
    for entity in ("vpn_enabled", "auto_zigbee_update"):
        assert not hass.states.get(f"switch.mock_title_{entity}")

        assert (entry := entity_registry.async_get(f"switch.mock_title_{entity}"))
        assert entry.disabled
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity", "setting"),
    [
        ("disable_leds", Settings.DISABLE_LEDS),
        ("led_night_mode", Settings.NIGHT_MODE),
        ("auto_zigbee_update", Settings.ZB_AUTOUPDATE),
        ("vpn_enabled", Settings.ENABLE_VPN),
    ],
)
async def test_switches(
    hass: HomeAssistant,
    entity: str,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    setting: Settings,
) -> None:
    """Test the SMLIGHT switches."""
    await setup_integration(hass, mock_config_entry)

    _page, _toggle = setting.value

    entity_id = f"switch.mock_title_{entity}"
    state = hass.states.get(entity_id)
    assert state is not None

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(mock_smlight_client.set_toggle.mock_calls) == 1
    mock_smlight_client.set_toggle.assert_called_once_with(_page, _toggle, True)

    event_function: Callable[[SettingsEvent], None] = next(
        (
            call_args[0][1]
            for call_args in mock_smlight_client.sse.register_settings_cb.call_args_list
            if setting == call_args[0][0]
        ),
        None,
    )

    async def _call_event_function(state: bool = True):
        event_function(SettingsEvent(page=_page, origin="ha", setting={_toggle: state}))
        await hass.async_block_till_done()

    await _call_event_function(state=True)

    state = hass.states.get(entity_id)
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(mock_smlight_client.set_toggle.mock_calls) == 2
    mock_smlight_client.set_toggle.assert_called_with(_page, _toggle, False)

    await _call_event_function(state=False)

    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF


async def test_push_update_keeps_poll_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pushed setting does not postpone the next poll."""
    await setup_integration(hass, mock_config_entry)
    _page, _toggle = Settings.DISABLE_LEDS.value
    event_function: Callable[[SettingsEvent], None] = next(
        call_args[0][1]
        for call_args in mock_smlight_client.sse.register_settings_cb.call_args_list
        if call_args[0][0] == Settings.DISABLE_LEDS
    )
    mock_smlight_client.get_info.reset_mock()

    freezer.tick(SCAN_INTERVAL - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    event_function(SettingsEvent(page=_page, origin="ha", setting={_toggle: True}))
    await hass.async_block_till_done()

    state = hass.states.get("switch.mock_title_disable_leds")
    assert state is not None
    assert state.state == STATE_ON
    mock_smlight_client.get_info.assert_not_called()

    freezer.tick(timedelta(minutes=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_smlight_client.get_info.assert_called_once()


async def test_push_update_recovers_failed_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pushed setting polls the device again after a failed poll."""
    await setup_integration(hass, mock_config_entry)
    _page, _toggle = Settings.DISABLE_LEDS.value
    event_function: Callable[[SettingsEvent], None] = next(
        call_args[0][1]
        for call_args in mock_smlight_client.sse.register_settings_cb.call_args_list
        if call_args[0][0] == Settings.DISABLE_LEDS
    )
    entity_id = "switch.mock_title_disable_leds"

    get_info = mock_smlight_client.get_info.side_effect
    mock_smlight_client.get_info.side_effect = SmlightConnectionError
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_smlight_client.get_info.side_effect = get_info
    mock_smlight_client.get_info.reset_mock()
    event_function(SettingsEvent(page=_page, origin="ha", setting={_toggle: True}))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    mock_smlight_client.get_info.assert_called_once()
