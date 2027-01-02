"""Support for the imap services."""

import asyncio
from contextlib import asynccontextmanager, suppress
from email.message import Message
from enum import StrEnum
import logging
from typing import Any

from aioimaplib import IMAP4_SSL, AioImapException, Response
import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, INVALID_COMMAND_CHARS, MAX_ERRORS
from .coordinator import ImapMessage, connect_to_server, get_message, get_parts
from .errors import InvalidAuth, InvalidFolder

_LOGGER = logging.getLogger(__name__)


class ImapService(StrEnum):
    """Store keys for IMAP services."""

    SEEN = "seen"
    MOVE = "move"
    DELETE = "delete"
    FETCH = "fetch"
    FETCH_PART = "fetch_part"


class ImapServiceArgument(StrEnum):
    """Store keys for IMAP service arguments."""

    ENTRY = "entry"
    UID = "uid"
    SEEN = "seen"
    TARGET_FOLDER = "target_folder"
    PART = "part"


def _command_argument(value: Any) -> str:
    """Validate a string that is passed as an IMAP command argument."""
    command_argument = cv.string(value)
    if INVALID_COMMAND_CHARS.search(command_argument):
        raise probatio.Invalid("NUL, CR and LF characters are not allowed")
    return command_argument


_SERVICE_UID_SCHEMA = probatio.Schema(
    {
        probatio.Required(ImapServiceArgument.ENTRY): cv.string,
        probatio.Required(ImapServiceArgument.UID): _command_argument,
    }
)

SERVICE_SEEN_SCHEMA = _SERVICE_UID_SCHEMA
SERVICE_MOVE_SCHEMA = _SERVICE_UID_SCHEMA.extend(
    {
        probatio.Optional(ImapServiceArgument.SEEN): cv.boolean,
        probatio.Required(ImapServiceArgument.TARGET_FOLDER): _command_argument,
    }
)
SERVICE_DELETE_SCHEMA = _SERVICE_UID_SCHEMA
SERVICE_FETCH_TEXT_SCHEMA = _SERVICE_UID_SCHEMA
SERVICE_FETCH_PART_SCHEMA = _SERVICE_UID_SCHEMA.extend(
    {
        probatio.Required(ImapServiceArgument.PART): cv.string,
    }
)


@asynccontextmanager
async def async_get_imap_client(hass: HomeAssistant, entry_id: str) -> IMAP4_SSL:
    """Get IMAP client and connect, as managed context."""
    if (entry := hass.config_entries.async_get_entry(entry_id)) is None or (
        entry.state is not ConfigEntryState.LOADED
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_entry",
        )
    if entry.runtime_data.auth_errors >= MAX_ERRORS:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        )
    try:
        client = await connect_to_server(entry.data)
    except InvalidAuth as exc:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from exc
    except InvalidFolder as exc:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_folder"
        ) from exc
    except (OSError, AioImapException) as exc:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="imap_server_fail",
            translation_placeholders={"error": str(exc)},
        ) from exc

    try:
        if client.uid_validity != entry.runtime_data.uid_validity:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="uid_validity_changed"
            )
        yield client
    finally:
        if client:
            with suppress(BaseException):
                await client.close()
            with suppress(BaseException):
                client.protocol.transport.close()


@callback
def raise_on_error(response: Response, translation_key: str) -> None:
    """Get error message from response."""
    if response.result != "OK":
        error: str = response.lines[0].decode("utf-8")
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={"error": error},
        )


async def _async_uid_command(
    client: IMAP4_SSL, command: str, uid: str, argument: str
) -> Response:
    """Run a command on a message with a timeout."""
    # Limitation of aioimaplib: it only applies its timeout to a UID FETCH
    return await asyncio.wait_for(client.uid(command, uid, argument), client.timeout)


@callback
def _get_fetched_message(response: Response, uid: str) -> ImapMessage:
    """Return the fetched message, a server does not report an unknown UID as error."""
    raise_on_error(response, "fetch_failed")
    if (message := get_message(response)) is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="message_not_found",
            translation_placeholders={"uid": uid},
        )
    return message


@callback
def _get_message_part(message: Message, part_key: str) -> Message:
    part: Message | Any = message
    for index in part_key.split(","):
        sub_parts = part.get_payload()
        try:
            assert isinstance(sub_parts, list)
            part = sub_parts[int(index)]
        except (AssertionError, ValueError, IndexError) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_part_index",
            ) from exc

    return part


async def _async_seen(call: ServiceCall) -> None:
    """Process mark as seen service call."""
    entry_id: str = call.data[ImapServiceArgument.ENTRY]
    uid: str = call.data[ImapServiceArgument.UID]
    _LOGGER.debug(
        "Mark message %s as seen. Entry: %s",
        uid,
        entry_id,
    )
    async with async_get_imap_client(call.hass, entry_id) as client:
        try:
            response = await _async_uid_command(client, "STORE", uid, "+FLAGS (\\Seen)")
        except (TimeoutError, AioImapException) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="imap_server_fail",
                translation_placeholders={"error": str(exc)},
            ) from exc
        raise_on_error(response, "seen_failed")


async def _async_move(call: ServiceCall) -> None:
    """Process move email service call."""
    entry_id: str = call.data[ImapServiceArgument.ENTRY]
    uid: str = call.data[ImapServiceArgument.UID]
    seen = bool(call.data.get(ImapServiceArgument.SEEN))
    target_folder: str = call.data[ImapServiceArgument.TARGET_FOLDER]
    _LOGGER.debug(
        "Move message %s to folder %s. Mark as seen: %s. Entry: %s",
        uid,
        target_folder,
        seen,
        entry_id,
    )
    async with async_get_imap_client(call.hass, entry_id) as client:
        try:
            if seen:
                response = await _async_uid_command(
                    client, "STORE", uid, "+FLAGS (\\Seen)"
                )
                raise_on_error(response, "seen_failed")
            response = await _async_uid_command(client, "COPY", uid, target_folder)
            raise_on_error(response, "copy_failed")
            response = await _async_uid_command(
                client, "STORE", uid, "+FLAGS (\\Deleted)"
            )
            raise_on_error(response, "delete_failed")
            response = await asyncio.wait_for(
                client.protocol.expunge(uid, by_uid=True), client.timeout
            )
            raise_on_error(response, "expunge_failed")
        except (TimeoutError, AioImapException) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="imap_server_fail",
                translation_placeholders={"error": str(exc)},
            ) from exc


async def _async_delete(call: ServiceCall) -> None:
    """Process deleting email service call."""
    entry_id: str = call.data[ImapServiceArgument.ENTRY]
    uid: str = call.data[ImapServiceArgument.UID]
    _LOGGER.debug(
        "Delete message %s. Entry: %s",
        uid,
        entry_id,
    )
    async with async_get_imap_client(call.hass, entry_id) as client:
        try:
            response = await _async_uid_command(
                client, "STORE", uid, "+FLAGS (\\Deleted)"
            )
            raise_on_error(response, "delete_failed")
            response = await asyncio.wait_for(
                client.protocol.expunge(uid, by_uid=True), client.timeout
            )
            raise_on_error(response, "expunge_failed")
        except (TimeoutError, AioImapException) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="imap_server_fail",
                translation_placeholders={"error": str(exc)},
            ) from exc


async def _async_fetch(call: ServiceCall) -> ServiceResponse:
    """Process fetch email service and return content."""
    entry_id: str = call.data[ImapServiceArgument.ENTRY]
    uid: str = call.data[ImapServiceArgument.UID]
    _LOGGER.debug(
        "Fetch text for message %s. Entry: %s",
        uid,
        entry_id,
    )
    async with async_get_imap_client(call.hass, entry_id) as client:
        try:
            response = await client.uid("FETCH", uid, "BODY.PEEK[]")
        except (TimeoutError, AioImapException) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="imap_server_fail",
                translation_placeholders={"error": str(exc)},
            ) from exc
        message = _get_fetched_message(response, uid)
    return {
        "text": message.text,
        "sender": message.sender,
        "subject": message.subject,
        "parts": get_parts(message.email_message),
        "date": message.date.isoformat() if message.date else None,
        "uid": uid,
    }


async def _async_fetch_part(call: ServiceCall) -> ServiceResponse:
    """Process fetch email part service and return content."""
    entry_id: str = call.data[ImapServiceArgument.ENTRY]
    uid: str = call.data[ImapServiceArgument.UID]
    part_key: str = call.data[ImapServiceArgument.PART]
    _LOGGER.debug(
        "Fetch part %s for message %s. Entry: %s",
        part_key,
        uid,
        entry_id,
    )
    async with async_get_imap_client(call.hass, entry_id) as client:
        try:
            response = await client.uid("FETCH", uid, "BODY.PEEK[]")
        except (TimeoutError, AioImapException) as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="imap_server_fail",
                translation_placeholders={"error": str(exc)},
            ) from exc
        message = _get_fetched_message(response, uid)
    part_data = _get_message_part(message.email_message, part_key)
    part_data_content = part_data.get_payload(decode=False)
    try:
        assert isinstance(part_data_content, str)
    except AssertionError as exc:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_part_index",
        ) from exc
    return {
        "part_data": part_data_content,
        "content_type": part_data.get_content_type(),
        "content_transfer_encoding": part_data.get("Content-Transfer-Encoding"),
        "filename": part_data.get_filename(),
        "part": part_key,
        "uid": uid,
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the imap services."""
    hass.services.async_register(
        DOMAIN, ImapService.SEEN, _async_seen, SERVICE_SEEN_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, ImapService.MOVE, _async_move, SERVICE_MOVE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, ImapService.DELETE, _async_delete, SERVICE_DELETE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        ImapService.FETCH,
        _async_fetch,
        SERVICE_FETCH_TEXT_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        ImapService.FETCH_PART,
        _async_fetch_part,
        SERVICE_FETCH_PART_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
