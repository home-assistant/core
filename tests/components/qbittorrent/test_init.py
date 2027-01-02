"""Test qBittorrent integration setup."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    LoginFailed,
    Unauthorized401Error,
)

from homeassistant.components.qbittorrent.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr


@pytest.mark.usefixtures("mock_qbittorrent")
@pytest.mark.parametrize(
    ("configured_url", "web_ui_url"),
    [
        ("http://localhost:8080", "http://localhost:8080"),
        (
            "https://test:test@[2001:db8::1]:9443/qbt/?key=test#fragment",
            "https://[2001:db8::1]:9443/qbt/",
        ),
        ("nas.test:9090/qbt", None),
    ],
)
async def test_configuration_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    configured_url: str,
    web_ui_url: str | None,
) -> None:
    """Set the Visit link on the existing service device."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_URL: configured_url}
    )
    identifier = (DOMAIN, mock_config_entry.entry_id)
    existing_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        configuration_url="https://old.example.com",
        entry_type=dr.DeviceEntryType.SERVICE,
        identifiers={identifier},
        manufacturer="QBittorrent",
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        identifier, mock_config_entry.entry_id
    )
    assert device is not None
    assert device.id == existing_device.id
    assert device.configuration_url == web_ui_url


@pytest.mark.parametrize(
    ("credentials", "client_arguments"),
    [
        pytest.param(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "adminadmin"},
            {"username": "admin", "password": "adminadmin"},
            id="password",
        ),
        pytest.param(
            {CONF_API_KEY: "qbt_test_key"}, {"api_key": "qbt_test_key"}, id="api_key"
        ),
    ],
)
async def test_setup_credentials(
    hass: HomeAssistant,
    sync_maindata: dict[str, Any],
    credentials: dict[str, str],
    client_arguments: dict[str, str],
) -> None:
    """Test setting up an entry with each login type."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://localhost:8080", CONF_VERIFY_SSL: False, **credentials},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.qbittorrent.helpers.Client", autospec=True
    ) as mock_client:
        mock_client.return_value.app_version.return_value = "v5.3.2"
        mock_client.return_value.sync_maindata.return_value = sync_maindata
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_client.assert_called_once_with(
        "http://localhost:8080", VERIFY_WEBUI_CERTIFICATE=False, **client_arguments
    )


@pytest.mark.parametrize(
    ("error", "state", "reauth_steps"),
    [
        pytest.param(
            APIConnectionError, ConfigEntryState.SETUP_RETRY, [], id="unreachable"
        ),
        pytest.param(
            Forbidden403Error,
            ConfigEntryState.SETUP_ERROR,
            ["reauth_api_key"],
            id="forbidden",
        ),
        pytest.param(
            Unauthorized401Error,
            ConfigEntryState.SETUP_ERROR,
            ["reauth_api_key"],
            id="unauthorized",
        ),
    ],
)
async def test_setup_api_key_error(
    hass: HomeAssistant,
    mock_qbittorrent: AsyncMock,
    error: type[Exception],
    state: ConfigEntryState,
    reauth_steps: list[str],
) -> None:
    """Test only a rejected API key asks for a new one during setup."""
    mock_qbittorrent.app_version.side_effect = error
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "http://localhost:8080",
            CONF_API_KEY: "qbt_test_key",
            CONF_VERIFY_SSL: False,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is state
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == reauth_steps


@pytest.mark.parametrize(
    ("error", "state", "reauth_steps"),
    [
        pytest.param(
            APIConnectionError, ConfigEntryState.SETUP_RETRY, [], id="unreachable"
        ),
        pytest.param(Forbidden403Error, ConfigEntryState.SETUP_RETRY, [], id="banned"),
        pytest.param(
            LoginFailed,
            ConfigEntryState.SETUP_ERROR,
            ["reauth_password"],
            id="login_failed",
        ),
    ],
)
async def test_setup_password_error(
    hass: HomeAssistant,
    mock_qbittorrent: AsyncMock,
    mock_config_entry: MockConfigEntry,
    error: type[Exception],
    state: ConfigEntryState,
    reauth_steps: list[str],
) -> None:
    """Test only a rejected password asks for a new one during setup."""
    mock_qbittorrent.auth_log_in.side_effect = error
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == reauth_steps


@pytest.mark.parametrize(
    ("credentials", "error", "reauth_steps"),
    [
        pytest.param(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "adminadmin"},
            LoginFailed,
            ["reauth_password"],
            id="password_rejected",
        ),
        pytest.param(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "adminadmin"},
            Forbidden403Error,
            [],
            id="password_banned",
        ),
        pytest.param(
            {CONF_API_KEY: "qbt_test_key"},
            Forbidden403Error,
            ["reauth_api_key"],
            id="api_key_rejected",
        ),
    ],
)
async def test_update_login_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_qbittorrent: AsyncMock,
    credentials: dict[str, str],
    error: type[Exception],
    reauth_steps: list[str],
) -> None:
    """Test a login error is reported when updating the data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://localhost:8080", CONF_VERIFY_SSL: False, **credentials},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    mock_qbittorrent.sync_maindata.side_effect = error
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "A login error occurred. Please check your credentials" in caplog.text
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == reauth_steps
    assert all(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)


@pytest.mark.parametrize(
    ("credentials", "error", "reauth_steps"),
    [
        pytest.param(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "adminadmin"},
            Unauthorized401Error,
            ["reauth_password"],
            id="password_rejected",
        ),
        pytest.param(
            {CONF_USERNAME: "admin", CONF_PASSWORD: "adminadmin"},
            Forbidden403Error,
            [],
            id="password_banned",
        ),
        pytest.param(
            {CONF_API_KEY: "qbt_test_key"},
            Forbidden403Error,
            ["reauth_api_key"],
            id="api_key_rejected",
        ),
    ],
)
async def test_get_torrents_login_error(
    hass: HomeAssistant,
    mock_qbittorrent: AsyncMock,
    credentials: dict[str, str],
    error: type[Exception],
    reauth_steps: list[str],
) -> None:
    """Test a login error is reported when getting the torrents."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://localhost:8080", CONF_VERIFY_SSL: False, **credentials},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    mock_qbittorrent.torrents_info.side_effect = error
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "get_all_torrents",
            {"torrent_filter": "all"},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "login_error"

    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == reauth_steps
