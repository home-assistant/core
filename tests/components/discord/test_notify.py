"""Test Discord notify."""

from contextlib import AbstractContextManager, nullcontext
from http import HTTPStatus
from pathlib import Path
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from aiohttp import ClientError
import nextcord
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.discord.const import DOMAIN
from homeassistant.components.homeassistant import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN, NotifyService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.url_download import async_download_url
from homeassistant.setup import async_setup_component

from . import TARGET_NAME, create_entry, setup_integration
from .conftest import ALLOWED_URL, CONTENT, MESSAGE, OTHER_URL, TARGET

LEGACY_SERVICE = "discord_bot"


@pytest.fixture
async def legacy_service(hass: HomeAssistant) -> None:
    """Set up the integration with its legacy notify action."""
    # The download errors are translated in the homeassistant domain
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_integration(hass, create_entry(hass))
    hass.config.allowlist_external_urls.add(f"{ALLOWED_URL}/")


async def _send_message(
    hass: HomeAssistant, data: dict[str, Any], targets: list[str] | None = None
) -> None:
    """Send a message with the legacy notify action."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        LEGACY_SERVICE,
        {"message": MESSAGE, "target": targets or [TARGET], "data": data},
        blocking=True,
    )


def _integration_log(caplog: pytest.LogCaptureFixture) -> str:
    """Return the log of the integration and the download helper.

    Other loggers, like the event bus, log the whole action data.
    """
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(
            ("homeassistant.components.discord", "homeassistant.helpers.url_download")
        )
    )


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_without_target_logs_error(
    hass: HomeAssistant,
    discord_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a message without a target is not sent."""
    await hass.services.async_call(
        NOTIFY_DOMAIN, LEGACY_SERVICE, {"message": MESSAGE}, blocking=True
    )

    assert "No target specified" in caplog.text
    discord_client.login.assert_not_awaited()


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_communication_error(
    hass: HomeAssistant, discord_client: MagicMock
) -> None:
    """Test send message raises on a Discord communication error."""
    discord_client.fetch_channel.side_effect = nextcord.HTTPException(
        MagicMock(status=500, reason="Server Error"), "error"
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await _send_message(hass, {})

    assert exc_info.value.translation_key == "communication_error"
    discord_client.close.assert_awaited_once()


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_images_to_multiple_targets(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
) -> None:
    """Test every target receives the content of every image."""
    image = tmp_path / "local.jpg"
    image.write_bytes(b"LocalContent")
    hass.config.allowlist_external_dirs.add(str(tmp_path))
    aioclient_mock.get(f"{ALLOWED_URL}/image.jpg", content=CONTENT)

    await _send_message(
        hass,
        {
            "images": [str(image)],
            "urls": [f"{ALLOWED_URL}/image.jpg"],
        },
        [TARGET, "9876543210"],
    )

    assert (
        discord_client.sent_files
        == [[("local.jpg", b"LocalContent"), ("image.jpg", CONTENT)]] * 2
    )


@pytest.mark.usefixtures("legacy_service")
@pytest.mark.parametrize(
    ("send_error", "expectation"),
    [
        pytest.param(None, nullcontext(), id="sent"),
        pytest.param(
            nextcord.HTTPException(
                MagicMock(status=500, reason="Server Error"), "error"
            ),
            pytest.raises(HomeAssistantError),
            id="failed",
        ),
    ],
)
async def test_send_message_local_images_opened_in_executor_and_closed(
    hass: HomeAssistant,
    discord_client: MagicMock,
    tmp_path: Path,
    send_error: Exception | None,
    expectation: AbstractContextManager[Any],
) -> None:
    """Test local images are read from disk while sending and closed afterwards."""
    image = tmp_path / "local.jpg"
    image.write_bytes(CONTENT)
    hass.config.allowlist_external_dirs.add(str(tmp_path))
    discord_client.fetch_channel.return_value.send.side_effect = send_error

    opened: list[tuple[nextcord.File, int]] = []
    file_class = nextcord.File

    def open_file(*args: Any) -> nextcord.File:
        file = file_class(*args)
        opened.append((file, threading.get_ident()))
        return file

    with (
        patch(
            "homeassistant.components.discord.notify.nextcord.File",
            side_effect=open_file,
        ),
        expectation,
    ):
        await _send_message(hass, {"images": [str(image)]})

    [(file, thread_id)] = opened
    assert file.fp.name == str(image)
    assert file.fp.closed
    assert thread_id != threading.get_ident()


@pytest.mark.usefixtures("legacy_service")
@pytest.mark.parametrize(
    ("path", "headers", "filename"),
    [
        pytest.param("/image.jpg?token=abc", {}, "image.jpg", id="from_path"),
        pytest.param("/a%0Ab.jpg", {}, "a%0Ab.jpg", id="encoded"),
        pytest.param("/höhe bild.jpg", {}, "höhe bild.jpg", id="not_encoded"),
        pytest.param(
            "/image.jpg",
            {"Content-Disposition": 'attachment; filename="other.jpg"'},
            "image.jpg",
            id="requested_name_first",
        ),
        pytest.param(
            "/snapshot",
            {"Content-Disposition": 'attachment; filename="other.jpg"'},
            "other.jpg",
            id="from_header",
        ),
        pytest.param(
            "/download?file=photo.jpg",
            {"Content-Type": "image/jpeg"},
            "download.jpg",
            id="extension_from_content_type",
        ),
        pytest.param(
            "/download",
            {"Content-Type": "application/octet-stream"},
            "download",
            id="no_media_type",
        ),
        pytest.param("/", {}, "attachment", id="default"),
        pytest.param(
            "/",
            {"Content-Type": "image/jpeg"},
            "attachment.jpg",
            id="default_extension_from_content_type",
        ),
    ],
)
async def test_send_message_with_url(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    path: str,
    headers: dict[str, str],
    filename: str,
) -> None:
    """Test sending a message with a file from an allowlisted URL."""
    url = f"{ALLOWED_URL}{path}"
    aioclient_mock.get(url, content=CONTENT, headers=headers)
    await _send_message(hass, {"urls": [url]})

    assert discord_client.sent_files == [[(filename, CONTENT)]]


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_with_url_redirects(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test 10 redirects to allowlisted URLs are followed."""
    for count in range(10):
        aioclient_mock.get(
            f"{ALLOWED_URL}/{count}",
            status=HTTPStatus.FOUND,
            headers={"Location": f"/{count + 1}"},
        )
    aioclient_mock.get(f"{ALLOWED_URL}/10", content=CONTENT)
    await _send_message(hass, {"urls": [f"{ALLOWED_URL}/0"]})

    assert discord_client.sent_files == [[("10", CONTENT)]]
    assert issue_registry.async_get_issue(DOMAIN, "url_not_allowed") is None


@pytest.mark.usefixtures("legacy_service")
@pytest.mark.parametrize(
    ("allowlist_entry", "has_issue"),
    [
        pytest.param(
            "https://user:pass@other.example/", True, id="entry_with_credentials"
        ),
        pytest.param(f"{OTHER_URL}/", False, id="entry_without_credentials"),
    ],
)
async def test_send_message_with_url_credentials(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
    allowlist_entry: str,
    has_issue: bool,
) -> None:
    """Test a URL with credentials works with both forms of allowlist entries."""
    hass.config.allowlist_external_urls.add(allowlist_entry)
    aioclient_mock.get(f"{OTHER_URL}/image.jpg", content=CONTENT)
    await _send_message(hass, {"urls": ["https://user:pass@other.example/image.jpg"]})

    assert discord_client.sent_files == [[("image.jpg", CONTENT)]]
    issue = issue_registry.async_get_issue(DOMAIN, "url_not_allowed")
    assert (issue is not None) is has_issue


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_with_url_credentials_redirect(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecation period also applies to a URL with credentials."""
    aioclient_mock.get(
        f"{ALLOWED_URL}/image.jpg",
        status=HTTPStatus.FOUND,
        headers={"Location": f"{OTHER_URL}/image.jpg"},
    )
    aioclient_mock.get(f"{OTHER_URL}/image.jpg", content=CONTENT)
    await _send_message(hass, {"urls": ["https://user:pass@allowed.example/image.jpg"]})

    assert discord_client.sent_files == [[("image.jpg", CONTENT)]]
    assert issue_registry.async_get_issue(DOMAIN, "url_not_allowed") is not None


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_with_url_not_allowed(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a file from a URL that isn't allowlisted is skipped."""
    await _send_message(hass, {"urls": [f"{OTHER_URL}/image.jpg?token=abc"]})

    assert aioclient_mock.call_count == 0
    assert discord_client.sent_files == [[]]
    log = _integration_log(caplog)
    assert (
        f"Skipping attachment: Downloading this URL from {OTHER_URL} is not allowed"
        in log
    )
    assert "token=abc" not in log
    assert issue_registry.async_get_issue(DOMAIN, "url_not_allowed") is None


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_with_url_redirect_not_allowed(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a redirect to a host that isn't allowlisted gives a deprecation warning."""
    other_urls = [f"{OTHER_URL}/1234?token=abc", "https://third.example/5678"]
    for count, other_url in enumerate(other_urls):
        aioclient_mock.get(
            f"{ALLOWED_URL}/image{count}.jpg",
            status=HTTPStatus.FOUND,
            headers={"Location": other_url},
        )
        aioclient_mock.get(other_url, content=CONTENT)
    await _send_message(
        hass, {"urls": [f"{ALLOWED_URL}/image0.jpg", f"{ALLOWED_URL}/image1.jpg"]}
    )

    assert discord_client.sent_files == [
        [("image0.jpg", CONTENT), ("image1.jpg", CONTENT)]
    ]
    origins = f"{OTHER_URL}/, https://third.example/"
    log = _integration_log(caplog)
    assert (
        f"Downloaded attachments from {origins}, which is not in"
        " allowlist_external_urls. This stops working in Home Assistant 2027.7.0" in log
    )
    assert "token=abc" not in log
    issue = issue_registry.async_get_issue(DOMAIN, "url_not_allowed")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {
        "origins": origins,
        "breaks_in_ha_version": "2027.7.0",
    }


@pytest.mark.usefixtures("legacy_service")
@pytest.mark.parametrize(
    "response",
    [
        pytest.param({"headers": {"Content-Length": "8000001"}}, id="too_large_header"),
        pytest.param({"content": b"x" * 8000001}, id="too_large_content"),
        pytest.param({"status": HTTPStatus.NOT_FOUND}, id="http_error"),
        pytest.param({"exc": TimeoutError}, id="timeout"),
        pytest.param({"exc": ClientError}, id="connection_error"),
        pytest.param(
            {"status": HTTPStatus.FOUND, "headers": {"Location": "/failed.jpg"}},
            id="too_many_redirects",
        ),
    ],
)
async def test_send_message_with_failed_url(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    response: dict[str, Any],
) -> None:
    """Test a file that can't be downloaded is skipped and the others are sent."""
    aioclient_mock.get(f"{ALLOWED_URL}/failed.jpg", **response)
    aioclient_mock.get(f"{ALLOWED_URL}/image.jpg", content=CONTENT)
    await _send_message(
        hass, {"urls": [f"{ALLOWED_URL}/failed.jpg", f"{ALLOWED_URL}/image.jpg"]}
    )

    assert discord_client.sent_files == [[("image.jpg", CONTENT)]]
    assert caplog.text.count("Skipping attachment: ") == 1


@pytest.mark.usefixtures("legacy_service")
async def test_send_message_with_malformed_url(
    hass: HomeAssistant,
    discord_client: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a malformed URL is skipped and the others are sent."""
    aioclient_mock.get(f"{ALLOWED_URL}/image.jpg", content=CONTENT)
    await _send_message(hass, {"urls": ["http://[bad", f"{ALLOWED_URL}/image.jpg"]})

    assert discord_client.sent_files == [[("image.jpg", CONTENT)]]
    assert caplog.text.count("Skipping attachment: ") == 1


@pytest.mark.usefixtures("legacy_service", "discord_client")
@pytest.mark.parametrize(
    ("data", "verify_ssl"),
    [
        pytest.param({}, True, id="default"),
        pytest.param({"verify_ssl": None}, True, id="empty"),
        pytest.param({"verify_ssl": False}, False, id="disabled"),
    ],
)
async def test_send_message_with_url_verify_ssl(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    data: dict[str, Any],
    verify_ssl: bool,
) -> None:
    """Test the verify_ssl option is used for the download."""
    url = f"{ALLOWED_URL}/image.jpg"
    aioclient_mock.get(url, content=CONTENT)
    with patch(
        "homeassistant.components.discord.notify.async_download_url",
        wraps=async_download_url,
    ) as download_mock:
        await _send_message(hass, {"urls": [url], **data})

    assert download_mock.call_args.args[2].verify_ssl is verify_ssl


async def test_notify_entity_send_message(hass: HomeAssistant) -> None:
    """Test sending a message through the notify entity."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    channel = Mock()
    channel.send = AsyncMock()

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(return_value=channel),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )

    channel.send.assert_awaited_once_with(MESSAGE)


async def test_notify_entity_target_not_found(hass: HomeAssistant) -> None:
    """Test the notify entity raises an error for an unknown target."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    not_found = nextcord.NotFound(Mock(status=404), "")

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(side_effect=not_found),
        ),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_user",
            new=AsyncMock(side_effect=not_found),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
        pytest.raises(HomeAssistantError, match=f"Target not found for ID: {TARGET}"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )


async def test_notify_entity_communication_error(hass: HomeAssistant) -> None:
    """Test the notify entity raises an error when sending fails."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    channel = Mock()
    channel.send = AsyncMock(side_effect=nextcord.HTTPException(Mock(status=400), ""))

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(return_value=channel),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
        pytest.raises(HomeAssistantError, match="Error communicating with Discord"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )
