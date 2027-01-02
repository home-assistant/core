"""Tests for the Philips TV ambilight."""

from unittest.mock import _Call, call

from haphilipsjs import PhilipsTV
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

LIGHT_ENTITY_ID = "light.philips_tv_ambilight"


async def setup_light(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    powerstate: str | None,
) -> None:
    """Set up the integration with the mocked TV."""
    mock_tv.json_feature_supported.return_value = False
    mock_tv.on = True
    mock_tv.powerstate = powerstate
    mock_tv.ambilight_mode = "manual"
    mock_tv.ambilight_modes = ["internal", "manual", "expert"]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("powerstate", "powerstate_after_read", "set_power_state_calls"),
    [
        pytest.param(
            "Standby", "Standby", [call("StandbyKeep")], id="standby-keeps-tv-awake"
        ),
        pytest.param("Standby", "On", [], id="tv-switched-on-meanwhile"),
        pytest.param("StandbyKeep", "StandbyKeep", [], id="already-kept-awake"),
        pytest.param("On", "On", [], id="tv-on"),
        pytest.param(None, None, [], id="no-powerstate"),
    ],
)
async def test_turn_on_keeps_tv_awake(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    powerstate: str | None,
    powerstate_after_read: str | None,
    set_power_state_calls: list[_Call],
) -> None:
    """Test turning on asks a TV in standby to stay awake.

    A TV in standby suspends shortly after it is switched off, which makes
    the ambilight go dark or flicker. The TV may have been switched on since
    the last poll, so the power state is read again right before the request.
    """
    await setup_light(hass, mock_tv, mock_config_entry, powerstate)

    async def get_power_state() -> None:
        mock_tv.powerstate = powerstate_after_read

    mock_tv.getPowerState.side_effect = get_power_state

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: LIGHT_ENTITY_ID,
            LightServiceArgument.EFFECT: "Mode: manual",
            LightServiceArgument.HS_COLOR: (25, 75),
            LightServiceArgument.BRIGHTNESS: 115,
        },
        blocking=True,
    )

    assert mock_tv.setPowerState.mock_calls == set_power_state_calls
    mock_tv.setAmbilightCached.assert_called_once()


@pytest.mark.parametrize(
    ("powerstate", "powerstate_after_read", "set_power_state_calls"),
    [
        pytest.param("StandbyKeep", "StandbyKeep", [call("Standby")], id="releases-tv"),
        pytest.param("StandbyKeep", "On", [], id="tv-switched-on-meanwhile"),
        pytest.param("Standby", "Standby", [], id="standby"),
        pytest.param("On", "On", [], id="tv-on"),
        pytest.param(None, None, [], id="no-powerstate"),
    ],
)
async def test_turn_off_lets_tv_sleep(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    powerstate: str | None,
    powerstate_after_read: str | None,
    set_power_state_calls: list[_Call],
) -> None:
    """Test turning off lets a TV that was kept awake sleep again.

    Requesting standby from a TV that is on switches it off, so the power
    state is read again right before the request.
    """
    await setup_light(hass, mock_tv, mock_config_entry, powerstate)

    async def get_power_state() -> None:
        mock_tv.powerstate = powerstate_after_read

    mock_tv.getPowerState.side_effect = get_power_state

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: LIGHT_ENTITY_ID},
        blocking=True,
    )

    assert mock_tv.setPowerState.mock_calls == set_power_state_calls
    mock_tv.setAmbilightMode.assert_called_once_with("internal")
