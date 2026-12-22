"""Attachments for notify entities."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import mimetypes
from pathlib import Path
import tempfile
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import media_source
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser

from .const import DOMAIN

TTS_MEDIA_SOURCE_PREFIX = f"{media_source.URI_SCHEME}tts/"


@dataclass(frozen=True, slots=True)
class Attachment:
    """Attachment for a notification message.

    The file at path is only valid during the send call. Read it before
    returning, and don't modify or delete it: it can be a temporary file that
    notify removes after the call, or a file in the user's media folder.
    """

    media_content_id: str
    """Media content ID of the attachment."""

    mime_type: str
    """MIME type of the attachment."""

    path: Path
    """Path to the attachment on disk."""


async def async_check_attachment_permissions(
    hass: HomeAssistant, attachments: list[dict[str, Any]], context: Context | None
) -> None:
    """Check read access to entities used as attachments."""
    if context is None or context.user_id is None:
        return

    if (user := await hass.auth.async_get_user(context.user_id)) is None:
        raise UnknownUser(context=context)

    for attachment in attachments:
        # Parse the id like media source does, so the checked entity id is the
        # one that is resolved.
        try:
            item = media_source.MediaSourceItem.from_uri(
                hass, attachment["media_content_id"], None
            )
        except ValueError:
            continue
        if item.domain not in ("camera", "image") or not item.identifier:
            continue
        entity_id = item.identifier
        if not user.permissions.check_entity(entity_id, POLICY_READ):
            raise Unauthorized(
                context=context, entity_id=entity_id, permission=POLICY_READ
            )


def _save_temp_file(content: bytes, suffix: str | None) -> Path:
    """Save content to a temporary file."""
    temp_file = tempfile.NamedTemporaryFile(
        mode="wb",
        suffix=suffix,
        delete=False,
    )
    path = Path(temp_file.name)
    try:
        with temp_file:
            temp_file.write(content)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def _remove_files(paths: list[Path]) -> None:
    """Remove temporary files."""
    for path in paths:
        path.unlink(missing_ok=True)


@asynccontextmanager
async def async_resolve_attachments(
    hass: HomeAssistant, attachments: list[dict[str, Any]]
) -> AsyncIterator[list[Attachment]]:
    """Resolve media source attachments to local files.

    Temporary files are removed when the context exits.
    """
    resolved: list[Attachment] = []
    temp_files: list[Path] = []
    try:
        for attachment in attachments:
            media_content_id: str = attachment["media_content_id"]

            if media_content_id.startswith(TTS_MEDIA_SOURCE_PREFIX) and (
                "tts" in hass.config.components
            ):
                # Generated speech is only in the TTS file cache once it is
                # done, so wait for the audio and save it to a temporary file.
                # Import locally so notify does not load tts and its
                # dependencies unless a TTS attachment is sent.
                from homeassistant.components import tts  # noqa: PLC0415

                # The helper parses the identifier without the source prefix.
                extension, audio = await tts.async_get_media_source_audio(
                    hass, media_content_id.removeprefix(TTS_MEDIA_SOURCE_PREFIX)
                )
                path = await hass.async_add_executor_job(
                    _save_temp_file, audio, f".{extension}"
                )
                temp_files.append(path)
                mime_type, _ = mimetypes.guess_type(path.name)
                resolved.append(
                    Attachment(
                        media_content_id,
                        mime_type or "application/octet-stream",
                        path,
                    )
                )
                continue

            if image := await media_source.async_get_media_image(
                hass, media_content_id
            ):
                path = await hass.async_add_executor_job(
                    _save_temp_file,
                    image.content,
                    mimetypes.guess_extension(image.mime_type, False),
                )
                temp_files.append(path)
                resolved.append(Attachment(media_content_id, image.mime_type, path))
                continue

            media = await media_source.async_resolve_media(hass, media_content_id, None)
            if media.path is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="local_attachments_only",
                    translation_placeholders={"media_content_id": media_content_id},
                )
            # Apply the same checks as the media source HTTP view for local files.
            if (
                media.mime_type.split("/")[0] not in media_source.MEDIA_MIME_TYPES
                or not await hass.async_add_executor_job(media.path.is_file)
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_attachment",
                    translation_placeholders={"media_content_id": media_content_id},
                )
            resolved.append(
                Attachment(
                    media_content_id,
                    attachment.get("media_content_type") or media.mime_type,
                    media.path,
                )
            )

        yield resolved
    finally:
        if temp_files:
            await hass.async_add_executor_job(_remove_files, temp_files)
