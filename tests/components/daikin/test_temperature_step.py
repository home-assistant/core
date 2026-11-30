"""Tests for storing the Daikin target temperature step across restarts."""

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
from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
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


async def _async_setup(hass: HomeAssistant, device: ZoneDevice) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="daikin_entry",
        unique_id=device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: device.mac},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


KEY = f"{DOMAIN}.daikin_entry.temperature_step"


def _stored(status: Any, version: int = 1) -> dict[str, Any]:
    return {"version": version, "minor_version": 1, "key": KEY, "data": status}


async def test_learned_step_is_saved(
    hass: HomeAssistant, hass_storage: dict[str, Any], brp069_device: ZoneDevice
) -> None:
    """The step pydaikin learns from a command is stored once."""
    await _async_setup(hass, brp069_device)
    assert KEY not in hass_storage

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

    assert hass_storage[KEY]["data"] == {"status": "inferred"}
    state = hass.states.get("climate.daikin_test")
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1.0


async def test_stored_step_is_restored(
    hass: HomeAssistant, hass_storage: dict[str, Any], brp069_device: ZoneDevice
) -> None:
    """The stored step is restored through pydaikin's setter on setup."""
    hass_storage[KEY] = _stored({"status": "inferred"})

    await _async_setup(hass, brp069_device)

    assert brp069_device.target_temperature_step_status == "inferred"
    state = hass.states.get("climate.daikin_test")
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1.0


@pytest.mark.parametrize(
    "stored",
    [
        _stored({"status": "half"}),
        _stored({"step": "inferred"}),
        _stored("inferred"),
        _stored({"status": "inferred"}, version=2),
        _stored({"status": "inferred"}, version=0),
        {"data": {"status": "inferred"}},
    ],
)
async def test_invalid_stored_step_is_ignored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    brp069_device: ZoneDevice,
    stored: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unusable stored data never fails the setup."""
    hass_storage[KEY] = stored

    await _async_setup(hass, brp069_device)

    assert brp069_device.target_temperature_step_status == "unknown"
    assert "Ignoring stored target temperature step" in caplog.text


async def test_step_not_stored_for_other_adapters(
    hass: HomeAssistant, hass_storage: dict[str, Any], zone_device: ZoneDevice
) -> None:
    """Adapters without a learned step neither restore nor save one."""
    status = PropertyMock(return_value="inferred")
    type(zone_device).target_temperature_step_status = status
    hass_storage[KEY] = _stored({"status": "confirmed"})

    await _async_setup(hass, zone_device)

    assert hass_storage[KEY]["data"] == {"status": "confirmed"}
    status.assert_not_called()


async def test_remove_entry_removes_stored_step(
    hass: HomeAssistant, hass_storage: dict[str, Any], brp069_device: ZoneDevice
) -> None:
    """Removing the config entry removes its stored step."""
    hass_storage[KEY] = _stored({"status": "inferred"})
    entry = await _async_setup(hass, brp069_device)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert KEY not in hass_storage
