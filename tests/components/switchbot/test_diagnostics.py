"""Tests for the diagnostics data provided by the Switchbot integration."""

from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.switchbot.const import (
    CONF_ENCRYPTION_KEY,
    CONF_KEY_ID,
    CONF_RETRY_COUNT,
    DEFAULT_RETRY_COUNT,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, CONF_NAME, CONF_SENSOR_TYPE
from homeassistant.core import HomeAssistant

from . import (
    LOCK_ULTRA_QUICK_KEY_SETTINGS,
    LOCK_ULTRA_SERVICE_INFO,
    WORELAY_SWITCH_1PM_SERVICE_INFO,
)


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics for config entry."""

    inject_bluetooth_service_info(hass, WORELAY_SWITCH_1PM_SERVICE_INFO)

    with patch(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotRelaySwitch.update",
        return_value=None,
    ):
        mock_config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_ADDRESS: "aa:bb:cc:dd:ee:ff",
                CONF_NAME: "test-name",
                CONF_SENSOR_TYPE: "relay_switch_1pm",
                CONF_KEY_ID: "ff",
                CONF_ENCRYPTION_KEY: "ffffffffffffffffffffffffffffffff",
            },
            unique_id="aabbccddeeaa",
            options={CONF_RETRY_COUNT: DEFAULT_RETRY_COUNT},
        )
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert result == snapshot(
        exclude=props("created_at", "modified_at", "entry_id", "time")
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_diagnostics_lock_ultra_quick_key(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test diagnostics include the Quick Key settings of a Lock Ultra."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)
    entry = mock_entry_encrypted_factory("lock_ultra")
    entry.add_to_hass(hass)

    with patch.multiple(
        "switchbot.SwitchbotLockUltra",
        update=AsyncMock(return_value=None),
        get_quick_key=AsyncMock(return_value=dict(LOCK_ULTRA_QUICK_KEY_SETTINGS)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["quick_key_settings"] == {
        **LOCK_ULTRA_QUICK_KEY_SETTINGS,
        "function": "lock_and_unlock",
    }
