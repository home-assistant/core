"""Tests for the ntfy integration."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aiontfy.exceptions import (
    NtfyConnectionError,
    NtfyHTTPError,
    NtfyTimeoutError,
    NtfyUnauthorizedAuthenticationError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.ntfy.const import CONF_TOPIC, DOMAIN, SUBENTRY_TYPE_TOPIC
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.const import (
    CONF_TOKEN,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


@pytest.mark.usefixtures("mock_aiontfy")
async def test_entry_setup_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test integration setup and unload."""

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_aiontfy", "mock_update_checker")
async def test_coordinators_poll(
    hass: HomeAssistant, mock_aiontfy: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the ntfy coordinators poll on their schedule."""
    # Self-hosted server, so the update entity is created and the version
    # coordinator has a listener to schedule its refreshes.
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="ntfy.example",
        data={
            CONF_URL: "https://ntfy.example/",
            CONF_USERNAME: None,
            CONF_TOKEN: "token",
            CONF_VERIFY_SSL: True,
        },
        entry_id="123456789",
        subentries_data=[
            ConfigSubentryData(
                data={CONF_TOPIC: "mytopic"},
                subentry_id="ABCDEF",
                subentry_type=SUBENTRY_TYPE_TOPIC,
                title="mytopic",
                unique_id="mytopic",
            )
        ],
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("update.ntfy_example_ntfy_version") is not None

    assert config_entry.runtime_data.account._update_interval_seconds == 900
    assert config_entry.runtime_data.version._update_interval_seconds == 10800

    mock_aiontfy.account.reset_mock()
    mock_aiontfy.version.reset_mock()

    # Advance past the account interval: the account coordinator polls
    # again, the version coordinator does not yet.
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_aiontfy.account.call_count == 1
    assert mock_aiontfy.version.call_count == 0

    # Advance to 3 hours after setup: the account coordinator has polled
    # every 15 minutes and the version coordinator has polled once.
    for _ in range(11):
        freezer.tick(timedelta(minutes=15, seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert mock_aiontfy.account.call_count == 12
    assert mock_aiontfy.version.call_count == 1


@pytest.mark.usefixtures("mock_aiontfy")
async def test_topic_device_via_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test topic device is linked to the account service device.

    The account service device is registered at setup so the topic device,
    which is created by the event/notify platforms, is always linked to it
    even when the sensor platform (which also creates the account device) is
    not loaded.
    """

    with patch("homeassistant.components.ntfy.PLATFORMS", [Platform.EVENT]):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    subentry_id = next(iter(config_entry.subentries))
    account_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, config_entry.entry_id), config_entry.entry_id
    )
    topic_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}_{subentry_id}"), config_entry.entry_id
    )

    assert account_device is not None
    assert topic_device is not None
    assert topic_device.via_device_id == account_device.id


@pytest.mark.parametrize(
    ("exception", "state"),
    [
        (
            NtfyUnauthorizedAuthenticationError(
                40101,
                401,
                "unauthorized",
                "https://ntfy.sh/docs/publish/#authentication",
            ),
            ConfigEntryState.SETUP_ERROR,
        ),
        (NtfyHTTPError(418001, 418, "I'm a teapot", ""), ConfigEntryState.SETUP_RETRY),
        (NtfyConnectionError, ConfigEntryState.SETUP_RETRY),
        (NtfyTimeoutError, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_config_entry_not_ready(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_aiontfy: AsyncMock,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Test config entry not ready."""

    mock_aiontfy.account.side_effect = exception
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is state


@pytest.mark.parametrize(
    ("exception", "state"),
    [
        (
            NtfyUnauthorizedAuthenticationError(
                40101,
                401,
                "unauthorized",
                "https://ntfy.sh/docs/publish/#authentication",
            ),
            ConfigEntryState.SETUP_ERROR,
        ),
        (NtfyHTTPError(418001, 418, "I'm a teapot", ""), ConfigEntryState.SETUP_RETRY),
        (NtfyConnectionError, ConfigEntryState.SETUP_RETRY),
        (NtfyTimeoutError, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_coordinator_update_exceptions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_aiontfy: AsyncMock,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Test config entry not ready from update failed in _async_update_data."""
    mock_aiontfy.account.side_effect = [None, exception]

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is state
