"""Test slack notifications."""

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components import notify
from homeassistant.components.notify import NotifyServiceArgument
from homeassistant.components.slack import DOMAIN
from homeassistant.components.slack.const import ATTR_FILE, ATTR_PATH
from homeassistant.components.slack.notify import ATTR_ICON, ATTR_THREAD_TS
from homeassistant.const import CONF_ICON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import CONF_DATA, TEAM_ID, mock_connection

SERVICE_NAME = "test_team"


async def _async_setup_notify_service(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry_data: dict[str, str],
) -> AsyncMock:
    """Set up the slack integration and mock the message client."""
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data, unique_id=TEAM_ID)
    entry.add_to_hass(hass)
    mock_connection(aioclient_mock)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.services.has_service(notify.DOMAIN, SERVICE_NAME)
    mock_fn = AsyncMock()
    entry.runtime_data.client.chat_postMessage = mock_fn
    return mock_fn


@pytest.mark.parametrize(
    ("entry_icon", "service_data", "expected_key", "expected_icon"),
    [
        pytest.param(
            ":robot_face:",
            {NotifyServiceArgument.MESSAGE: "test"},
            "icon_emoji",
            ":robot_face:",
            id="default_emoji",
        ),
        pytest.param(
            "default_icon",
            {
                NotifyServiceArgument.MESSAGE: "test",
                NotifyServiceArgument.DATA: {ATTR_ICON: ":new:"},
            },
            "icon_emoji",
            ":new:",
            id="emoji_overrides_default",
        ),
        pytest.param(
            "https://example.com/hass.png",
            {NotifyServiceArgument.MESSAGE: "test"},
            "icon_url",
            "https://example.com/hass.png",
            id="default_icon_url",
        ),
        pytest.param(
            "default_icon",
            {
                NotifyServiceArgument.MESSAGE: "test",
                NotifyServiceArgument.DATA: {ATTR_ICON: "https://example.com/hass.png"},
            },
            "icon_url",
            "https://example.com/hass.png",
            id="icon_url_overrides_default",
        ),
    ],
)
async def test_message_icon(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry_icon: str,
    service_data: dict[str, str],
    expected_key: str,
    expected_icon: str,
) -> None:
    """Test that the message icon comes from the entry data or the service data."""
    mock_fn = await _async_setup_notify_service(
        hass, aioclient_mock, CONF_DATA | {CONF_ICON: entry_icon}
    )

    await hass.services.async_call(
        notify.DOMAIN, SERVICE_NAME, service_data, blocking=True
    )

    mock_fn.assert_called_once()
    _, kwargs = mock_fn.call_args
    assert kwargs[expected_key] == expected_icon


async def test_message_as_reply(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Tests that a message pointer will be passed to Slack if specified."""
    mock_fn = await _async_setup_notify_service(hass, aioclient_mock, CONF_DATA)

    expected_ts = "1624146685.064129"
    await hass.services.async_call(
        notify.DOMAIN,
        SERVICE_NAME,
        {
            NotifyServiceArgument.MESSAGE: "test",
            NotifyServiceArgument.DATA: {ATTR_THREAD_TS: expected_ts},
        },
        blocking=True,
    )

    mock_fn.assert_called_once()
    _, kwargs = mock_fn.call_args
    assert kwargs["thread_ts"] == expected_ts


async def test_invalid_message_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Tests that invalid message data raises an error and sends no message."""
    mock_fn = await _async_setup_notify_service(hass, aioclient_mock, CONF_DATA)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            notify.DOMAIN,
            SERVICE_NAME,
            {
                NotifyServiceArgument.MESSAGE: "test",
                NotifyServiceArgument.DATA: {"not_a_valid_key": "value"},
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "invalid_message_data"
    mock_fn.assert_not_called()


@pytest.mark.parametrize(
    ("error_no", "translation_key"),
    [
        pytest.param(errno.ENOENT, "os_read_not_found", id="not_found"),
        pytest.param(errno.EACCES, "os_read_permission_denied", id="permission"),
        pytest.param(errno.EISDIR, "os_read_is_directory", id="is_directory"),
        pytest.param(errno.EIO, "os_read_error", id="fallback"),
    ],
)
async def test_local_file_read_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    error_no: int,
    translation_key: str,
) -> None:
    """Tests that a local file read error raises and uploads nothing."""
    await _async_setup_notify_service(hass, aioclient_mock, CONF_DATA)
    client = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.client
    client.conversations_list = AsyncMock(
        return_value={"channels": [{"name": "test_channel", "id": "C1"}]}
    )
    client.files_upload_v2 = AsyncMock()
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    file_path = str(tmp_path / "file.jpg")
    Path(file_path).write_bytes(b"jpg")

    with (
        patch(
            "homeassistant.components.slack.utils.aiofiles.open",
            side_effect=OSError(error_no, os.strerror(error_no)),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            notify.DOMAIN,
            SERVICE_NAME,
            {
                NotifyServiceArgument.MESSAGE: "test",
                NotifyServiceArgument.DATA: {ATTR_FILE: {ATTR_PATH: file_path}},
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": file_path}
    client.files_upload_v2.assert_not_called()
