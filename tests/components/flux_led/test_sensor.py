"""Tests for flux_led sensor platform."""

from homeassistant.core import HomeAssistant

from . import (
    FLUX_DISCOVERY,
    _mock_config_entry_for_bulb,
    _mocked_bulb,
    _patch_discovery,
    _patch_wifibulb,
)


async def test_paired_remotes_sensor(hass: HomeAssistant) -> None:
    """Test that the paired remotes sensor has the correct value."""
    config_entry = _mock_config_entry_for_bulb(hass)
    bulb = _mocked_bulb()
    bulb.discovery = FLUX_DISCOVERY
    with _patch_discovery(device=FLUX_DISCOVERY), _patch_wifibulb(device=bulb):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = "sensor.bulb_rgbcw_ddeeff_paired_remotes"
    assert hass.states.get(entity_id).state == "2"
