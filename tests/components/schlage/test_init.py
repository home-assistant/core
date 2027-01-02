"""Tests for the Schlage integration."""

from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import aiohttp
from botocore.exceptions import BotoCoreError
from freezegun.api import FrozenDateTimeFactory
from pycognito.exceptions import WarrantException
from pyschlage.exceptions import Error, NotAuthorizedError
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.schlage.const import DOMAIN, UPDATE_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceRegistry

from . import MockSchlageConfigEntry


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(NotAuthorizedError, id="not_authorized"),
        pytest.param(WarrantException, id="warrant_exception"),
    ],
)
async def test_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage_authenticate: Mock,
    exception: type[Exception],
) -> None:
    """Test failed auth on setup."""
    mock_schlage_authenticate.side_effect = exception
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_schlage_authenticate.assert_called_once_with(
        "asdf@asdf.com", "hunter2", session=async_get_clientsession(hass)
    )
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "schlage_auth_failed"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(Error, id="schlage_error"),
        pytest.param(aiohttp.ClientError, id="client_error"),
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(BotoCoreError, id="botocore_error"),
    ],
)
async def test_auth_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage_authenticate: Mock,
    exception: type[Exception],
) -> None:
    """Test transient error during authentication triggers retry."""
    mock_schlage_authenticate.side_effect = exception
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_schlage_authenticate.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "schlage_refresh_failed"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(Error, id="schlage_error"),
        pytest.param(aiohttp.ClientError, id="client_error"),
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(BotoCoreError, id="botocore_error"),
    ],
)
async def test_update_data_fails(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
    exception: type[Exception],
) -> None:
    """Test that we properly handle API errors."""
    mock_schlage.get_locks.side_effect = exception
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_schlage.get_locks.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_update_data_auth_error(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
) -> None:
    """Test that we properly handle API errors."""
    mock_schlage.get_locks.side_effect = NotAuthorizedError
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_schlage.get_locks.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "schlage_auth_failed"


async def test_update_data_get_logs_auth_error(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
    mock_lock: Mock,
) -> None:
    """Test that we properly handle API errors."""
    mock_schlage.get_locks.return_value = [mock_lock]
    mock_schlage.get_logs.side_effect = NotAuthorizedError
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_schlage.get_locks.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "schlage_auth_failed"


async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage_authenticate: Mock,
) -> None:
    """Test the Schlage configuration entry loading/unloading."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_schlage_authenticate.assert_called_once_with(
        "asdf@asdf.com", "hunter2", session=async_get_clientsession(hass)
    )
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_lock_device_registry(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_added_config_entry: MockSchlageConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test lock is added to device registry."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "test"), mock_added_config_entry.entry_id
    )
    assert device == snapshot


async def test_auto_add_device(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_added_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_lock_attrs: dict[str, Any],
    mock_lock_factory: Callable[[], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new devices are auto-added to the device registry."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "test"), mock_added_config_entry.entry_id
    )
    assert device is not None
    all_devices = dr.async_entries_for_config_entry(
        device_registry, mock_added_config_entry.entry_id
    )
    assert len(all_devices) == 1

    mock_lock_attrs["device_id"] = "test2"
    new_mock_lock = mock_lock_factory()
    mock_schlage.get_locks.return_value = [mock_lock, new_mock_lock]

    # Make the coordinator refresh data.
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    new_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "test2"), mock_added_config_entry.entry_id
    )
    assert new_device is not None

    all_devices = dr.async_entries_for_config_entry(
        device_registry, mock_added_config_entry.entry_id
    )
    assert len(all_devices) == 2


async def test_auto_remove_device(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_added_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new devices are auto-added to the device registry."""
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "test"), mock_added_config_entry.entry_id
        )
        is not None
    )

    mock_schlage.get_locks.return_value = []

    # Make the coordinator refresh data.
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "test"), mock_added_config_entry.entry_id
        )
        is None
    )
    all_devices = dr.async_entries_for_config_entry(
        device_registry, mock_added_config_entry.entry_id
    )
    assert len(all_devices) == 0
