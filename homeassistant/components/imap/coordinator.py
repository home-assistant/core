"""Coordinator for imap integration."""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
import email
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
import logging
import re
from typing import TYPE_CHECKING, Any, override

from aioimaplib import AUTH, IMAP4_SSL, NONAUTH, SELECTED, AioImapException, Response

from homeassistant.const import (
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    CONTENT_TYPE_TEXT_PLAIN,
)
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    TemplateError,
)
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.template import Template
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.ssl import (
    SSLCipherList,
    client_context,
    create_no_verify_ssl_context,
)

from .const import (
    CONF_CHARSET,
    CONF_CUSTOM_EVENT_DATA_TEMPLATE,
    CONF_EVENT_MESSAGE_DATA,
    CONF_FOLDER,
    CONF_MAX_MESSAGE_SIZE,
    CONF_SEARCH,
    CONF_SERVER,
    CONF_SSL_CIPHER_LIST,
    DEFAULT_MAX_MESSAGE_SIZE,
    DOMAIN,
    MAX_ERRORS,
    MESSAGE_DATA_OPTIONS,
)
from .errors import InvalidAuth, InvalidFolder

if TYPE_CHECKING:
    from . import ImapConfigEntry

_LOGGER = logging.getLogger(__name__)

BACKOFF_TIME = 10

EVENT_IMAP = "imap_content"
MAX_EVENT_DATA_BYTES = 32168

DIAGNOSTICS_ATTRIBUTES = ["date", "initial"]

STORAGE_VERSION = 1

# Limitation of aioimaplib: it does not parse UIDVALIDITY from the SELECT response
UID_VALIDITY_RE = re.compile(rb"\[UIDVALIDITY (\d+)\]", re.IGNORECASE)


class ImapClient(IMAP4_SSL):  # type: ignore[misc]
    """IMAP client that keeps the UIDVALIDITY of the selected folder.

    A UID only identifies a message as long as the UIDVALIDITY is the same.
    """

    uid_validity: str | None = None


@callback
def async_get_store(
    hass: HomeAssistant, entry: ImapConfigEntry
) -> Store[dict[str, str | None]]:
    """Return the store for the `Message-ID` of the last message processed."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}", owner=entry)


async def connect_to_server(data: Mapping[str, Any]) -> IMAP4_SSL:
    """Connect to imap server and return client."""
    ssl_cipher_list: str = data.get(CONF_SSL_CIPHER_LIST, SSLCipherList.PYTHON_DEFAULT)
    if data.get(CONF_VERIFY_SSL, True):
        ssl_context = client_context(ssl_cipher_list=SSLCipherList(ssl_cipher_list))
    else:
        ssl_context = create_no_verify_ssl_context()
    client = ImapClient(data[CONF_SERVER], data[CONF_PORT], ssl_context=ssl_context)
    _LOGGER.debug(
        "Wait for hello message from server %s on port %s, verify_ssl: %s",
        data[CONF_SERVER],
        data[CONF_PORT],
        data.get(CONF_VERIFY_SSL, True),
    )
    try:
        await client.wait_hello_from_server()
        if client.protocol.state == NONAUTH:
            _LOGGER.debug(
                "Authenticating with %s on server %s",
                data[CONF_USERNAME],
                data[CONF_SERVER],
            )
            await client.login(data[CONF_USERNAME], data[CONF_PASSWORD])
        if client.protocol.state not in {AUTH, SELECTED}:
            raise InvalidAuth("Invalid username or password")
        if client.protocol.state == AUTH:
            _LOGGER.debug(
                "Selecting mail folder %s on server %s",
                data[CONF_FOLDER],
                data[CONF_SERVER],
            )
            response = await client.select(data[CONF_FOLDER])
            if client.protocol.state == SELECTED:
                for line in response.lines:
                    if match := UID_VALIDITY_RE.search(line):
                        client.uid_validity = match[1].decode()
        if client.protocol.state != SELECTED:
            raise InvalidFolder(f"Folder {data[CONF_FOLDER]} is invalid")
    finally:
        # There is no transport if the connection was never established
        if client.protocol.state != SELECTED and client.protocol.transport is not None:
            client.protocol.transport.close()
    return client


class ImapMessage:
    """Class to parse an RFC822 email message."""

    def __init__(self, raw_message: bytes | bytearray) -> None:
        """Initialize IMAP message."""
        self.email_message = email.message_from_bytes(raw_message)

    @staticmethod
    def _decode_payload(part: Message) -> str:
        """Try to decode text payloads.

        Common text encodings are quoted-printable or base64.
        Falls back to the raw content part if decoding fails.
        """
        try:
            decoded_payload: Any = part.get_payload(decode=True)
            if TYPE_CHECKING:
                assert isinstance(decoded_payload, bytes)
            content_charset = part.get_content_charset() or "utf-8"
            return decoded_payload.decode(content_charset)
        except ValueError:
            # return undecoded payload
            return str(part.get_payload())

    @property
    def headers(self) -> dict[str, tuple[str, ...]]:
        """Get the email headers."""
        header_base: dict[str, tuple[str, ...]] = {}
        for key, value in self.email_message.items():
            header_instances: tuple[str, ...] = (str(value),)
            if header_base.setdefault(key, header_instances) != header_instances:
                header_base[key] += header_instances
        return header_base

    @property
    def message_id(self) -> str | None:
        """Get the message ID."""
        value: str
        for header, value in self.email_message.items():
            if header == "Message-ID":
                return value
        return None

    @property
    def date(self) -> datetime | None:
        """Get the date the email was sent."""
        # See https://www.rfc-editor.org/rfc/rfc2822#section-3.3
        date_str: str | None
        if (date_str := self.email_message["Date"]) is None:
            return None
        try:
            mail_dt_tm = parsedate_to_datetime(date_str)
        except ValueError:
            _LOGGER.debug(
                "Parsed date %s is not compliant with rfc2822#section-3.3", date_str
            )
            return None
        return mail_dt_tm

    @property
    def sender(self) -> str:
        """Get the parsed message sender from the email."""
        return str(parseaddr(self.email_message["From"])[1])

    @property
    def subject(self) -> str:
        """Decode the message subject."""
        decoded_header = decode_header(self.email_message["Subject"] or "")
        subject_header = make_header(decoded_header)
        return str(subject_header)

    @property
    def text(self) -> str:
        """Get the message text from the email.

        Will look for text/plain or use/ text/html if not found.
        """
        message_text: str | None = None
        message_html: str | None = None
        message_untyped_text: str | None = None

        part: Message
        for part in self.email_message.walk():
            if part.get_content_type() == CONTENT_TYPE_TEXT_PLAIN:
                if message_text is None:
                    message_text = self._decode_payload(part)
            elif part.get_content_type() == "text/html":
                if message_html is None:
                    message_html = self._decode_payload(part)
            elif (
                part.get_content_type().startswith("text")
                and message_untyped_text is None
            ):
                message_untyped_text = str(part.get_payload())

        if message_text is not None and message_text.strip():
            return message_text

        if message_html:
            return message_html

        if message_untyped_text:
            return message_untyped_text

        return str(self.email_message.get_payload())


@callback
def get_message(response: Response) -> ImapMessage | None:
    """Return the message from a fetch response, or None if it no longer exists."""
    for line in response.lines:
        if isinstance(line, bytearray):
            return ImapMessage(line)
    return None


@callback
def get_parts(message: Message, prefix: str | None = None) -> dict[str, Any]:
    """Return information about the parts of a multipart message."""
    parts: dict[str, Any] = {}
    if not message.is_multipart():
        return {}
    for index, part in enumerate(message.get_payload(), 0):
        if TYPE_CHECKING:
            assert isinstance(part, Message)
        key = f"{prefix},{index}" if prefix else f"{index}"
        if part.is_multipart():
            parts |= get_parts(part, key)
            continue
        parts[key] = {"content_type": part.get_content_type()}
        if filename := part.get_filename():
            parts[key]["filename"] = filename
        if content_transfer_encoding := part.get("Content-Transfer-Encoding"):
            parts[key]["content_transfer_encoding"] = content_transfer_encoding

    return parts


class ImapDataUpdateCoordinator(DataUpdateCoordinator[int | None]):
    """Base class for imap client."""

    config_entry: ImapConfigEntry
    custom_event_template: Template | None

    def __init__(
        self,
        hass: HomeAssistant,
        imap_client: IMAP4_SSL,
        entry: ImapConfigEntry,
        update_interval: timedelta | None,
    ) -> None:
        """Initiate imap client."""
        self.imap_client = imap_client
        self.uid_validity = imap_client.uid_validity
        self.auth_errors: int = 0
        self._last_message_uid: str | None = None
        self._last_message_id: str | None = None
        self._store = async_get_store(hass, entry)
        self.custom_event_template = None
        self._diagnostics_data: dict[str, Any] = {}
        self._event_data_keys: list[str] = entry.data.get(
            CONF_EVENT_MESSAGE_DATA, MESSAGE_DATA_OPTIONS
        )
        self._max_event_size: int = entry.data.get(
            CONF_MAX_MESSAGE_SIZE, DEFAULT_MAX_MESSAGE_SIZE
        )
        _custom_event_template = entry.data.get(CONF_CUSTOM_EVENT_DATA_TEMPLATE)
        if _custom_event_template is not None:
            self.custom_event_template = Template(_custom_event_template, hass=hass)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=update_interval,
        )

    @override
    async def _async_setup(self) -> None:
        """Restore the `Message-ID` of the last message processed."""
        if (stored := await self._store.async_load()) is not None:
            self._last_message_id = stored["message_id"]

    async def async_start(self) -> None:
        """Start coordinator."""

    async def _async_reconnect_if_needed(self) -> None:
        """Connect to imap server."""
        if self.imap_client is None:
            self.imap_client = await connect_to_server(self.config_entry.data)
            self.auth_errors = 0
            if self.imap_client.uid_validity != self.uid_validity:
                self.uid_validity = self.imap_client.uid_validity
                # The same UID can now be another message
                self._last_message_uid = None

    async def _async_process_event(self, last_message_uid: str) -> None:
        """Send a event for the last message if the last message was changed."""
        response = await self.imap_client.uid("FETCH", last_message_uid, "BODY.PEEK[]")
        if response.result == "OK":
            if (message := get_message(response)) is None:
                _LOGGER.debug("Message with UID %s no longer exists", last_message_uid)
                return
            # Set `initial` to `False` if the last message is triggered again
            initial: bool = True
            if (message_id := message.message_id) == self._last_message_id:
                initial = False
            data = {
                "entry_id": self.config_entry.entry_id,
                "server": self.config_entry.data[CONF_SERVER],
                "username": self.config_entry.data[CONF_USERNAME],
                "search": self.config_entry.data[CONF_SEARCH],
                "folder": self.config_entry.data[CONF_FOLDER],
                "initial": initial,
                "date": message.date,
                "sender": message.sender,
                "subject": message.subject,
                "uid": last_message_uid,
                "parts": get_parts(message.email_message),
            }
            data.update({key: getattr(message, key) for key in self._event_data_keys})
            if self.custom_event_template is not None:
                try:
                    data["custom"] = self.custom_event_template.async_render(
                        data | {"text": message.text}, parse_result=True
                    )
                    _LOGGER.debug(
                        "IMAP custom template (%s) for msguid"
                        " %s (%s) rendered to: %s, initial: %s",
                        self.custom_event_template,
                        last_message_uid,
                        message_id,
                        data["custom"],
                        initial,
                    )
                except TemplateError as err:
                    data["custom"] = None
                    _LOGGER.error(
                        "Error rendering IMAP custom template (%s) for msguid %s "
                        "failed with message: %s",
                        self.custom_event_template,
                        last_message_uid,
                        err,
                    )
            if "text" in data:
                data["text"] = message.text[: self._max_event_size]
            self._update_diagnostics(data)
            if (size := len(json_bytes(data))) > MAX_EVENT_DATA_BYTES:
                _LOGGER.warning(
                    "Custom imap_content event skipped, size (%s) exceeds "
                    "the maximal event size (%s), sender: %s, subject: %s",
                    size,
                    MAX_EVENT_DATA_BYTES,
                    message.sender,
                    message.subject,
                )
                return

            @callback
            def async_send_event(hass: HomeAssistant) -> None:
                hass.bus.async_fire(EVENT_IMAP, data)
                self._last_message_id = message_id

            if self.hass.state in (CoreState.not_running, CoreState.starting):
                # Automations do not listen for events until Home Assistant has started
                self.config_entry.async_on_unload(
                    async_at_started(self.hass, async_send_event)
                )
            else:
                async_send_event(self.hass)
            _LOGGER.debug(
                "Message with id %s (%s) processed,"
                " sender: %s, subject: %s, initial: %s",
                last_message_uid,
                message_id,
                message.sender,
                message.subject,
                initial,
            )

    async def _async_fetch_number_of_messages(self) -> int | None:
        """Fetch last message and messages count."""
        await self._async_reconnect_if_needed()
        await self.imap_client.noop()
        result, lines = await self.imap_client.uid_search(
            self.config_entry.data[CONF_SEARCH],
            charset=self.config_entry.data[CONF_CHARSET],
        )
        if result != "OK":
            raise UpdateFailed(
                "Invalid response for search"
                f" '{self.config_entry.data[CONF_SEARCH]}':"
                f" {result} / {lines[0]}"
            )
        # Check we do have returned items.
        #
        # In rare cases, when no UID's are returned,
        # only the status line is returned, and not an empty line.
        # See: https://github.com/home-assistant/core/issues/132042
        #
        # Strictly the RfC notes that 0 or more numbers should be returned
        # delimited by a space.
        #
        # See: https://datatracker.ietf.org/doc/html/rfc3501#section-7.2.5
        if len(lines) == 1 or not (count := len(message_ids := lines[0].split())):
            self._last_message_uid = None
            return 0
        last_message_uid = (
            str(message_ids[-1:][0], encoding=self.config_entry.data[CONF_CHARSET])
            if count
            else None
        )
        if (
            count
            and last_message_uid is not None
            and self._last_message_uid != last_message_uid
        ):
            self._last_message_uid = last_message_uid
            await self._async_process_event(last_message_uid)

        return count

    async def _cleanup(self, log_error: bool = False) -> None:
        """Close resources."""
        if client := self.imap_client:
            try:
                if client.has_pending_idle():
                    client.idle_done()
                await client.stop_wait_server_push()
                await client.close()
                await client.logout()
            except AioImapException, TimeoutError:
                if log_error:
                    _LOGGER.debug("Error while cleaning up imap connection")
            finally:
                # A failed close or logout leaves the connection open
                client.protocol.transport.close()
                self.imap_client = None

    async def shutdown(self, *_: Any) -> None:
        """Close resources and store the last message processed."""
        try:
            await self._cleanup(log_error=True)
        finally:
            self._store.async_delay_save(lambda: {"message_id": self._last_message_id})

    def _update_diagnostics(self, data: dict[str, Any]) -> None:
        """Update the diagnostics."""
        self._diagnostics_data.update(
            {key: value for key, value in data.items() if key in DIAGNOSTICS_ATTRIBUTES}
        )
        custom: Any | None = data.get("custom")
        self._diagnostics_data["custom_template_data_type"] = str(type(custom))
        self._diagnostics_data["custom_template_result_length"] = (
            None if custom is None else len(f"{custom}")
        )
        self._diagnostics_data["event_time"] = dt_util.now().isoformat()

    @property
    def diagnostics_data(self) -> dict[str, Any]:
        """Return diagnostics info."""
        return self._diagnostics_data


class ImapPollingDataUpdateCoordinator(ImapDataUpdateCoordinator):
    """Class for imap client."""

    def __init__(
        self, hass: HomeAssistant, imap_client: IMAP4_SSL, entry: ImapConfigEntry
    ) -> None:
        """Initiate imap client."""
        _LOGGER.debug(
            "Connected to server %s using IMAP polling", entry.data[CONF_SERVER]
        )
        super().__init__(hass, imap_client, entry, timedelta(seconds=10))

    @override
    async def _async_update_data(self) -> int | None:
        """Update the number of unread emails."""
        if self.auth_errors >= MAX_ERRORS:
            raise ConfigEntryAuthFailed
        try:
            messages = await self._async_fetch_number_of_messages()
        except (
            AioImapException,
            UpdateFailed,
            OSError,
        ) as ex:
            await self._cleanup()
            self.async_set_update_error(ex)
            raise UpdateFailed from ex
        except InvalidFolder as ex:
            # pylint: disable-next=home-assistant-log-and-raise
            _LOGGER.warning("Selected mailbox folder is invalid")
            await self._cleanup()
            self.async_set_update_error(ex)
            raise ConfigEntryError("Selected mailbox folder is invalid.") from ex
        except InvalidAuth as ex:
            self.auth_errors += 1
            await self._cleanup()
            self.async_set_update_error(ex)
            # Without scheduled polling there are no retries to wait for
            if (
                self.auth_errors < MAX_ERRORS
                and not self.config_entry.pref_disable_polling
            ):
                raise UpdateFailed from ex
            self.auth_errors = MAX_ERRORS
            raise ConfigEntryAuthFailed from ex

        return messages


class ImapPushDataUpdateCoordinator(ImapDataUpdateCoordinator):
    """Class for imap client."""

    def __init__(
        self, hass: HomeAssistant, imap_client: IMAP4_SSL, entry: ImapConfigEntry
    ) -> None:
        """Initiate imap client."""
        _LOGGER.debug("Connected to server %s using IMAP push", entry.data[CONF_SERVER])
        super().__init__(hass, imap_client, entry, None)
        self._push_wait_task: asyncio.Task[None] | None = None
        self.number_of_messages: int | None = None

    @override
    async def _async_update_data(self) -> int | None:
        """Update the number of unread emails."""
        if self.auth_errors >= MAX_ERRORS:
            raise ConfigEntryAuthFailed
        # Read before starting the loop, the first refresh must not fail the setup
        recovering = not self.last_update_success
        await self.async_start()
        if recovering:
            raise UpdateFailed
        return self.number_of_messages

    @override
    async def async_start(self) -> None:
        """Start coordinator."""
        if self._push_wait_task and not self._push_wait_task.done():
            return
        self._push_wait_task = self.hass.async_create_background_task(
            self._async_wait_push_loop(), "Wait for IMAP data push"
        )

    async def _async_wait_push_loop(self) -> None:
        """Wait for data push from server."""
        idle: asyncio.Future | None = None
        while self.auth_errors < MAX_ERRORS:
            try:
                self.number_of_messages = await self._async_fetch_number_of_messages()
            except InvalidAuth as ex:
                self.auth_errors += 1
                await self._cleanup()
                self.async_set_update_error(ex)
                if self.auth_errors < MAX_ERRORS:
                    _LOGGER.warning("Authentication failed, retrying")
                    await asyncio.sleep(BACKOFF_TIME)
                else:
                    _LOGGER.warning(
                        "Login rejected %s times, starting reauthentication",
                        MAX_ERRORS,
                    )
                    self.config_entry.async_start_reauth(self.hass)
                continue
            except InvalidFolder as ex:
                _LOGGER.warning("Selected mailbox folder is invalid")
                await self._cleanup()
                self.async_set_update_error(ex)
                await asyncio.sleep(BACKOFF_TIME)
                continue
            except (
                UpdateFailed,
                AioImapException,
                OSError,
            ) as ex:
                await self._cleanup()
                self.async_set_update_error(ex)
                await asyncio.sleep(BACKOFF_TIME)
                continue
            else:
                self.async_set_updated_data(self.number_of_messages)

            try:
                idle = await self.imap_client.idle_start()
                await self.imap_client.wait_server_push()
                self.imap_client.idle_done()
                async with asyncio.timeout(10):
                    await idle

            except AioImapException, TimeoutError:
                _LOGGER.debug(
                    "Lost %s (will attempt to reconnect after %s s)",
                    self.config_entry.data[CONF_SERVER],
                    BACKOFF_TIME,
                )
                await self._cleanup()
                await asyncio.sleep(BACKOFF_TIME)

            finally:
                # Ensure no pending IDLE future survives
                if idle is not None and not idle.done():
                    idle.cancel()
                    _LOGGER.debug(
                        "Canceling IDLE wait for %s",
                        self.config_entry.data[CONF_SERVER],
                    )
                    try:
                        await idle
                    except asyncio.CancelledError:
                        if (
                            current_task := asyncio.current_task()
                        ) and current_task.cancelling():
                            raise
                    except AioImapException:
                        pass

    @override
    async def shutdown(self, *_: Any) -> None:
        """Close resources."""
        if self._push_wait_task:
            self._push_wait_task.cancel()
        await super().shutdown()
