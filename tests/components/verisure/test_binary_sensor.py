"""Tests for the Verisure binary sensors."""

from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.verisure.const import DEFAULT_SCAN_INTERVAL
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import OVERVIEW

LOCK_ENTITY_ID = "lock.front_door"
SECURE_MODE_ENTITY_ID = "binary_sensor.front_door_secure_mode"


def _overview_with_lock(**fields: Any) -> list[dict[str, Any]]:
    """Return an overview with extra fields on the lock."""
    overview = deepcopy(OVERVIEW)
    overview[0]["data"]["installation"]["smartLocks"][0].update(fields)
    return overview


def _overview_without_locks() -> list[dict[str, Any]]:
    """Return an overview without locks."""
    overview = deepcopy(OVERVIEW)
    overview[0]["data"]["installation"]["smartLocks"] = []
    return overview


async def _async_setup(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up the binary sensor and lock platforms."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.verisure.PLATFORMS",
        [Platform.BINARY_SENSOR, Platform.LOCK],
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()


async def _async_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Trigger a scheduled coordinator refresh."""
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("secure_mode", "expected_state"),
    [
        pytest.param("ACTIVE", STATE_ON, id="active"),
        pytest.param("INACTIVE", STATE_OFF, id="inactive"),
        pytest.param("SOMETHING_NEW", STATE_UNKNOWN, id="unexpected"),
    ],
)
async def test_secure_mode(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    secure_mode: str,
    expected_state: str,
) -> None:
    """Test the secure mode state and that it shares the device of the lock."""
    mock_verisure.request.return_value = _overview_with_lock(secureMode=secure_mode)

    await _async_setup(hass, mock_config_entry)

    assert hass.states.get(SECURE_MODE_ENTITY_ID).state == expected_state
    entry = entity_registry.async_get(SECURE_MODE_ENTITY_ID)
    assert entry.unique_id == "lock-1_secure_mode"
    assert entry.device_id == entity_registry.async_get(LOCK_ENTITY_ID).device_id


@pytest.mark.parametrize(
    "lock_fields",
    [
        pytest.param({"secureMode": "NOT_APPLICABLE"}, id="not_applicable"),
        pytest.param({"secureMode": None}, id="null"),
        pytest.param({}, id="missing_field"),
    ],
)
async def test_secure_mode_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    lock_fields: dict[str, Any],
) -> None:
    """Test no secure mode entity is created for locks without support."""
    mock_verisure.request.return_value = _overview_with_lock(**lock_fields)

    await _async_setup(hass, mock_config_entry)

    assert hass.states.get(LOCK_ENTITY_ID) is not None
    assert hass.states.get(SECURE_MODE_ENTITY_ID) is None


async def test_secure_mode_update_and_missing_lock(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
) -> None:
    """Test the state follows updates and the lock can disappear and return."""
    mock_verisure.request.return_value = _overview_with_lock(secureMode="INACTIVE")
    await _async_setup(hass, mock_config_entry)
    assert hass.states.get(SECURE_MODE_ENTITY_ID).state == STATE_OFF

    mock_verisure.request.return_value = _overview_with_lock(secureMode="ACTIVE")
    await _async_update(hass, freezer)
    assert hass.states.get(SECURE_MODE_ENTITY_ID).state == STATE_ON

    mock_verisure.request.return_value = _overview_without_locks()
    await _async_update(hass, freezer)
    assert hass.states.get(SECURE_MODE_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_verisure.request.return_value = _overview_with_lock(secureMode="ACTIVE")
    await _async_update(hass, freezer)
    assert hass.states.get(SECURE_MODE_ENTITY_ID).state == STATE_ON
