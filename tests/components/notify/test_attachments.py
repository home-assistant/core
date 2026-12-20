"""Tests for notify attachments."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockModule,
    MockUser,
    mock_integration,
    setup_test_component_platform,
)

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import media_source
from homeassistant.components.notify import (
    DOMAIN,
    Attachment,
    NotifyEntity,
    NotifyEntityFeature,
    NotifyService,
)
from homeassistant.components.notify.attachments import (
    async_check_attachment_permissions,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)

from .test_init import help_async_setup_entry_init, help_async_unload_entry

ENTITY_ID = "notify.test"
CAMERA_ATTACHMENT = {
    "media_content_id": "media-source://camera/camera.front_door",
    "media_content_type": "image/jpeg",
}
LOCAL_ATTACHMENT_ID = "media-source://media_source/local/video.mp4"


class MockNotifyEntityAttachments(MockEntity, NotifyEntity):
    """Mock notify entity that records the attachments it receives."""

    def __init__(self, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self.send_message_mock = AsyncMock()
        self.received_attachments: list[Attachment] = []
        self.paths_existed: list[bool] = []

    async def async_send_message(
        self,
        message: str,
        title: str | None = None,
        *,
        attachments: list[Attachment] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a notification message."""
        self.received_attachments = attachments or []
        self.paths_existed = [
            attachment.path.exists() for attachment in self.received_attachments
        ]
        await self.send_message_mock(message, title=title, attachments=attachments)


async def _setup_entity(hass: HomeAssistant, *entities: NotifyEntity) -> None:
    """Set up notify entities from a config entry."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, list(entities), from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)


@pytest.fixture
async def entity(
    hass: HomeAssistant, config_flow_fixture: None
) -> MockNotifyEntityAttachments:
    """Set up a notify entity that supports attachments."""
    entity = MockNotifyEntityAttachments(
        name="test",
        entity_id=ENTITY_ID,
        supported_features=NotifyEntityFeature.ATTACHMENTS,
    )
    await _setup_entity(hass, entity)
    return entity


@pytest.fixture
def local_file(tmp_path: Path) -> Path:
    """Return a local media file."""
    path = tmp_path / "video.mp4"
    path.write_bytes(b"video")
    return path


@pytest.fixture
def mock_media(local_file: Path) -> Generator[None]:
    """Mock a camera image and a local media file."""
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            side_effect=[media_source.MediaImage(b"jpeg", "image/jpeg"), None],
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/local/video.mp4", mime_type="video/mp4", path=local_file
            ),
        ),
    ):
        yield


async def _send(
    hass: HomeAssistant,
    attachments: str | list[dict[str, str]],
    context: Context | None = None,
) -> None:
    """Send a message with attachments."""
    await hass.services.async_call(
        DOMAIN,
        NotifyService.SEND_MESSAGE,
        {
            "entity_id": ENTITY_ID,
            "message": "Test message",
            "attachments": attachments,
        },
        blocking=True,
        context=context,
    )


@pytest.mark.usefixtures("mock_media")
async def test_send_message_with_attachments(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments, local_file: Path
) -> None:
    """Test attachments are resolved to local files for the entity."""
    await _send(
        hass,
        [
            CAMERA_ATTACHMENT,
            {"media_content_id": LOCAL_ATTACHMENT_ID, "media_content_type": ""},
        ],
    )

    entity.send_message_mock.assert_awaited_once()
    camera, local = entity.received_attachments
    assert camera.media_content_id == CAMERA_ATTACHMENT["media_content_id"]
    assert camera.mime_type == "image/jpeg"
    assert camera.path.suffix == ".jpg"
    assert local == Attachment(LOCAL_ATTACHMENT_ID, "video/mp4", local_file)
    assert entity.paths_existed == [True, True]
    # The temporary camera image is removed, the local media file is kept.
    assert not camera.path.exists()
    assert local_file.exists()
    assert hass.states.get(ENTITY_ID).state != STATE_UNKNOWN


@pytest.mark.parametrize(
    ("tts_media_id", "identifier"),
    [
        pytest.param(
            "media-source://tts/tts.test?message=Hello",
            "tts.test?message=Hello",
            id="message",
        ),
        pytest.param(
            "media-source://tts/-stream-/token.mp3",
            "-stream-/token.mp3",
            id="result_stream",
        ),
    ],
)
async def test_tts_attachment(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    tts_media_id: str,
    identifier: str,
) -> None:
    """Test TTS audio is generated and saved to a temporary file."""
    hass.config.components.add("tts")
    with patch(
        "homeassistant.components.tts.async_get_media_source_audio",
        return_value=("mp3", b"audio"),
    ) as mock_get_audio:
        await _send(
            hass,
            [{"media_content_id": tts_media_id, "media_content_type": "audio/mpeg"}],
        )

    mock_get_audio.assert_awaited_once_with(hass, identifier)
    (attachment,) = entity.received_attachments
    assert attachment.media_content_id == tts_media_id
    assert attachment.mime_type == "audio/mpeg"
    assert attachment.path.suffix == ".mp3"
    assert entity.paths_existed == [True]
    assert not attachment.path.exists()


async def test_tts_attachment_tts_not_loaded(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments
) -> None:
    """Test TTS attachments go through media source when TTS is not loaded."""
    with (
        patch(
            "homeassistant.components.tts.async_get_media_source_audio",
        ) as mock_get_audio,
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=media_source.Unresolvable("Unknown media source: tts"),
        ),
        pytest.raises(media_source.Unresolvable, match="Unknown media source: tts"),
    ):
        await _send(
            hass,
            [
                {
                    "media_content_id": "media-source://tts/tts.test?message=Hello",
                    "media_content_type": "audio/mpeg",
                }
            ],
        )

    mock_get_audio.assert_not_called()
    entity.send_message_mock.assert_not_awaited()


@pytest.mark.usefixtures("mock_media")
async def test_temp_files_removed_when_send_fails(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments
) -> None:
    """Test temporary files are removed when sending fails."""
    entity.send_message_mock.side_effect = HomeAssistantError("Send failed")

    with pytest.raises(HomeAssistantError, match="Send failed"):
        await _send(hass, [CAMERA_ATTACHMENT])

    (camera,) = entity.received_attachments
    assert entity.paths_existed == [True]
    assert not camera.path.exists()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


async def test_media_content_type_overrides_mime_type(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments, local_file: Path
) -> None:
    """Test the selected media content type is used as mime type."""
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=None,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/local/video.mp4",
                mime_type="video/mp4",
                path=local_file,
            ),
        ),
    ):
        await _send(
            hass,
            [
                {
                    "media_content_id": LOCAL_ATTACHMENT_ID,
                    "media_content_type": "video/webm",
                }
            ],
        )

    assert entity.received_attachments == [
        Attachment(LOCAL_ATTACHMENT_ID, "video/webm", local_file)
    ]


@pytest.mark.usefixtures("config_flow_fixture")
async def test_attachments_not_supported(hass: HomeAssistant) -> None:
    """Test attachments to an entity without the feature are rejected."""
    entity = MockNotifyEntityAttachments(name="test", entity_id=ENTITY_ID)
    await _setup_entity(hass, entity)

    with pytest.raises(
        ServiceValidationError,
        match="Notify entity notify.test does not support attachments",
    ):
        await _send(hass, [CAMERA_ATTACHMENT])

    entity.send_message_mock.assert_not_awaited()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.usefixtures("config_flow_fixture", "mock_media")
async def test_mixed_support_entities(hass: HomeAssistant) -> None:
    """Test entities with support still send when another target has none."""
    supported = MockNotifyEntityAttachments(
        name="supported",
        entity_id="notify.supported",
        supported_features=NotifyEntityFeature.ATTACHMENTS,
    )
    unsupported = MockNotifyEntityAttachments(
        name="unsupported", entity_id="notify.unsupported"
    )
    await _setup_entity(hass, supported, unsupported)

    with pytest.raises(
        ServiceValidationError,
        match="Notify entity notify.unsupported does not support attachments",
    ):
        await hass.services.async_call(
            DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                "entity_id": ["notify.supported", "notify.unsupported"],
                "message": "Test message",
                "attachments": [CAMERA_ATTACHMENT],
            },
            blocking=True,
        )

    supported.send_message_mock.assert_awaited_once()
    assert len(supported.received_attachments) == 1
    assert hass.states.get("notify.supported").state != STATE_UNKNOWN
    unsupported.send_message_mock.assert_not_awaited()
    assert hass.states.get("notify.unsupported").state == STATE_UNKNOWN


@pytest.mark.usefixtures("config_flow_fixture")
async def test_empty_attachments_not_passed(hass: HomeAssistant) -> None:
    """Test an empty attachment list is not passed to the entity."""
    entity = MockNotifyEntityAttachments(name="test", entity_id=ENTITY_ID)
    await _setup_entity(hass, entity)

    await _send(hass, [])

    entity.send_message_mock.assert_awaited_once_with(
        "Test message", title=None, attachments=None
    )


@pytest.mark.parametrize(
    ("file_name", "mime_type"),
    [
        pytest.param("missing.mp4", "video/mp4", id="missing_file"),
        pytest.param("notes.txt", "text/plain", id="not_media"),
    ],
)
async def test_invalid_local_attachment(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    tmp_path: Path,
    file_name: str,
    mime_type: str,
) -> None:
    """Test local files that are missing or not media are rejected."""
    (tmp_path / "notes.txt").write_text("secret")
    path = tmp_path / file_name
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=None,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url=f"/media/local/{file_name}", mime_type=mime_type, path=path
            ),
        ),
        pytest.raises(
            ServiceValidationError,
            match="is not an existing audio, video, or image file",
        ),
    ):
        await _send(
            hass,
            [
                {
                    "media_content_id": f"media-source://media_source/local/{file_name}",
                    "media_content_type": mime_type,
                }
            ],
        )

    entity.send_message_mock.assert_not_awaited()


async def test_attachment_without_local_path(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments
) -> None:
    """Test media sources without a local file are rejected."""
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=None,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="http://example.com/video.mp4", mime_type="video/mp4"
            ),
        ),
        pytest.raises(
            ServiceValidationError,
            match=(
                "Attachment media-source://radio_browser/station is not a local file. Only media"
                " sources that provide a local file are supported as attachments"
            ),
        ),
    ):
        await _send(
            hass,
            [
                {
                    "media_content_id": "media-source://radio_browser/station",
                    "media_content_type": "",
                }
            ],
        )

    entity.send_message_mock.assert_not_awaited()


async def test_unknown_media_source(
    hass: HomeAssistant, entity: MockNotifyEntityAttachments
) -> None:
    """Test an unknown media source raises."""
    with pytest.raises(media_source.MediaSourceError):
        await _send(
            hass,
            [
                {
                    "media_content_id": "media-source://unknown/id",
                    "media_content_type": "",
                }
            ],
        )

    entity.send_message_mock.assert_not_awaited()


@pytest.mark.parametrize("domain", ["camera", "image"])
@pytest.mark.parametrize("suffix", ["", "\n"], ids=["plain", "trailing_newline"])
async def test_attachment_permission_denied(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    hass_admin_user: MockUser,
    domain: str,
    suffix: str,
) -> None:
    """Test entity attachments need read permission on the entity."""
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {ENTITY_ID: {"control": True}}}}
    )
    attachment_entity_id = f"{domain}.test"

    with pytest.raises(Unauthorized) as err:
        await _send(
            hass,
            [
                {
                    "media_content_id": (
                        f"media-source://{domain}/{attachment_entity_id}{suffix}"
                    ),
                    "media_content_type": "image/jpeg",
                }
            ],
            Context(user_id=hass_admin_user.id),
        )

    assert err.value.entity_id == attachment_entity_id
    assert err.value.permission == POLICY_READ
    entity.send_message_mock.assert_not_awaited()


@pytest.mark.parametrize(
    "media_content_id",
    [
        pytest.param("https://example.com/image.jpg", id="not_media_source"),
        pytest.param("media-source://camera", id="no_identifier"),
        pytest.param("media-source://media_source/local/image.jpg", id="other"),
    ],
)
async def test_attachment_permission_not_entity(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    hass_admin_user: MockUser,
    media_content_id: str,
) -> None:
    """Test attachments that are not entities need no entity permission."""
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {ENTITY_ID: {"control": True}}}}
    )

    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=None,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=media_source.Unresolvable("Not resolvable"),
        ),
        pytest.raises(media_source.Unresolvable),
    ):
        await _send(
            hass,
            [
                {
                    "media_content_id": media_content_id,
                    "media_content_type": "image/jpeg",
                }
            ],
            Context(user_id=hass_admin_user.id),
        )

    entity.send_message_mock.assert_not_awaited()


@pytest.mark.usefixtures("mock_media")
async def test_attachment_permission_admin(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    hass_admin_user: MockUser,
) -> None:
    """Test an admin user can attach entities."""
    await _send(hass, [CAMERA_ATTACHMENT], Context(user_id=hass_admin_user.id))

    entity.send_message_mock.assert_awaited_once()


@pytest.mark.parametrize(
    "attachments",
    [
        pytest.param("media-source://camera/camera.front_door", id="string"),
        pytest.param([{"media_content_type": "image/jpeg"}], id="missing_id"),
    ],
)
async def test_invalid_attachments(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    attachments: str | list[dict[str, str]],
) -> None:
    """Test invalid attachments are rejected by the schema."""
    with pytest.raises(probatio.Invalid):
        await _send(hass, attachments)

    entity.send_message_mock.assert_not_awaited()


async def test_attachment_permission_unknown_user(hass: HomeAssistant) -> None:
    """Test an unknown user is rejected."""
    with pytest.raises(UnknownUser):
        await async_check_attachment_permissions(
            hass, [CAMERA_ATTACHMENT], Context(user_id="unknown")
        )


class MockNotifyEntitySyncAttachments(MockEntity, NotifyEntity):
    """Mock sync notify entity that supports attachments."""

    def __init__(self, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self.send_message_mock = MagicMock()

    def send_message(
        self,
        message: str,
        title: str | None = None,
        *,
        attachments: list[Attachment] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a notification message."""
        self.send_message_mock(message, title=title, attachments=attachments)


@pytest.mark.usefixtures("config_flow_fixture")
@pytest.mark.parametrize(
    ("supported_features", "expected_title"),
    [
        pytest.param(
            NotifyEntityFeature.ATTACHMENTS | NotifyEntityFeature.TITLE,
            "My title",
            id="title",
        ),
        pytest.param(NotifyEntityFeature.ATTACHMENTS, None, id="no_title"),
    ],
)
async def test_sync_entity_attachments(
    hass: HomeAssistant,
    local_file: Path,
    supported_features: NotifyEntityFeature,
    expected_title: str | None,
) -> None:
    """Test a sync entity receives attachments in send_message."""
    entity = MockNotifyEntitySyncAttachments(
        name="test", entity_id=ENTITY_ID, supported_features=supported_features
    )
    await _setup_entity(hass, entity)

    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=None,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/local/video.mp4", mime_type="video/mp4", path=local_file
            ),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                "entity_id": ENTITY_ID,
                "message": "Test message",
                "title": "My title",
                "attachments": [
                    {"media_content_id": LOCAL_ATTACHMENT_ID, "media_content_type": ""}
                ],
            },
            blocking=True,
        )

    entity.send_message_mock.assert_called_once_with(
        "Test message",
        title=expected_title,
        attachments=[Attachment(LOCAL_ATTACHMENT_ID, "video/mp4", local_file)],
    )
    assert hass.states.get(ENTITY_ID).state != STATE_UNKNOWN


@pytest.mark.parametrize("failing_method", ["write", "__exit__"])
async def test_temp_file_removed_when_write_fails(
    hass: HomeAssistant,
    entity: MockNotifyEntityAttachments,
    tmp_path: Path,
    failing_method: str,
) -> None:
    """Test the temporary file is removed when writing or closing it fails."""
    temp_path = tmp_path / "image.jpg"
    temp_path.touch()
    temp_file = MagicMock()
    temp_file.name = str(temp_path)
    getattr(temp_file, failing_method).side_effect = OSError("Disk full")
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            return_value=media_source.MediaImage(b"jpeg", "image/jpeg"),
        ),
        patch(
            "homeassistant.components.notify.attachments.tempfile.NamedTemporaryFile",
            return_value=temp_file,
        ),
        pytest.raises(OSError, match="Disk full"),
    ):
        await _send(hass, [CAMERA_ATTACHMENT])

    assert not temp_path.exists()
    entity.send_message_mock.assert_not_awaited()


class MockNotifyEntitySyncKwargs(MockEntity, NotifyEntity):
    """Mock sync notify entity that records the keyword arguments it gets."""

    def __init__(self, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self.send_message_mock = MagicMock()

    def send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a notification message."""
        self.send_message_mock(message, title=title, **kwargs)


@pytest.mark.usefixtures("config_flow_fixture")
async def test_sync_entity_without_attachments_gets_no_keyword(
    hass: HomeAssistant,
) -> None:
    """Test a sync entity gets no attachments keyword when none are sent."""
    entity = MockNotifyEntitySyncKwargs(name="test", entity_id=ENTITY_ID)
    await _setup_entity(hass, entity)

    await hass.services.async_call(
        DOMAIN,
        NotifyService.SEND_MESSAGE,
        {"entity_id": ENTITY_ID, "message": "Test message"},
        blocking=True,
    )

    entity.send_message_mock.assert_called_once_with("Test message", title=None)
