"""Tests for keeping the Daikin target temperature step in the config entry."""

from typing import Any
from unittest.mock import PropertyMock

from pydaikin.daikin_brp069 import DaikinBRP069
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.daikin.const import (
    CONF_TARGET_TEMPERATURE_STEP_STATUS,
    DOMAIN,
    KEY_MAC,
)
from homeassistant.const import CONF_HOST, TargetKey
from homeassistant.core import HomeAssistant

from .conftest import ZoneDevice


@pytest.fixture
def brp069_device(zone_device: ZoneDevice) -> ZoneDevice:
    """Return the mocked device with pydaikin's BRP069 step properties."""
    zone_device.__class__ = DaikinBRP069
    zone_device.TARGET_TEMPERATURE_STEP = DaikinBRP069.TARGET_TEMPERATURE_STEP
    zone_device.TARGET_TEMPERATURE_STEP_STATUSES = (
        DaikinBRP069.TARGET_TEMPERATURE_STEP_STATUSES
    )
    zone_device._step_status = "unknown"
    for name in ("target_temperature_step", "target_temperature_step_status"):
        setattr(type(zone_device), name, getattr(DaikinBRP069, name))
    return zone_device


async def _async_setup(
    hass: HomeAssistant, device: ZoneDevice, status: Any = None
) -> MockConfigEntry:
    data = {CONF_HOST: "127.0.0.1", KEY_MAC: device.mac}
    if status is not None:
        data[CONF_TARGET_TEMPERATURE_STEP_STATUS] = status
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id="daikin_entry", unique_id=device.mac, data=data
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_learned_step_is_saved(
    hass: HomeAssistant, brp069_device: ZoneDevice
) -> None:
    """The step pydaikin learns from a command is saved in the config entry."""
    entry = await _async_setup(hass, brp069_device)
    assert CONF_TARGET_TEMPERATURE_STEP_STATUS not in entry.data

    async def _set(values: dict[str, Any]) -> None:
        brp069_device._step_status = "inferred"

    brp069_device.set.side_effect = _set
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.daikin_test",
            ClimateServiceArgument.TEMPERATURE: 22.5,
        },
        blocking=True,
    )

    assert entry.data[CONF_TARGET_TEMPERATURE_STEP_STATUS] == "inferred"
    state = hass.states.get("climate.daikin_test")
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1.0


async def test_stored_step_is_restored(
    hass: HomeAssistant, brp069_device: ZoneDevice
) -> None:
    """The saved step is restored through pydaikin's setter on setup."""
    await _async_setup(hass, brp069_device, "inferred")

    assert brp069_device.target_temperature_step_status == "inferred"
    state = hass.states.get("climate.daikin_test")
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1.0


@pytest.mark.parametrize("stored", ["half", 1, ["inferred"]])
async def test_invalid_stored_step_is_ignored(
    hass: HomeAssistant,
    brp069_device: ZoneDevice,
    stored: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unusable saved step never fails the setup."""
    await _async_setup(hass, brp069_device, stored)

    assert brp069_device.target_temperature_step_status == "unknown"
    assert "Ignoring stored target temperature step" in caplog.text


async def test_step_not_stored_for_other_adapters(
    hass: HomeAssistant, zone_device: ZoneDevice
) -> None:
    """Adapters without a learned step neither restore nor save one."""
    status = PropertyMock(return_value="inferred")
    type(zone_device).target_temperature_step_status = status

    entry = await _async_setup(hass, zone_device, "confirmed")

    assert entry.data[CONF_TARGET_TEMPERATURE_STEP_STATUS] == "confirmed"
    status.assert_not_called()
