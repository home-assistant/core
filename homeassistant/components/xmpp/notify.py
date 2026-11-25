"""XMPP notification service."""

from concurrent.futures import TimeoutError as FutTimeoutError
from http import HTTPStatus
import logging
import mimetypes
import pathlib
import random
import string
from typing import TYPE_CHECKING, Any, override

import probatio
import requests
import slixmpp
from slixmpp.exceptions import IqError, IqTimeout, XMPPError
from slixmpp.plugins.xep_0363.http_upload import (
    FileTooBig,
    FileUploadError,
    UploadServiceNotFound,
)
from slixmpp.xmlstream.xmlstream import NotConnectedError

from homeassistant.components.notify import (
    ATTR_TITLE_DEFAULT,
    PLATFORM_SCHEMA as NOTIFY_PLATFORM_SCHEMA,
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_RECIPIENT,
    CONF_RESOURCE,
    CONF_ROOM,
    CONF_SENDER,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, template as template_helper
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import CONF_TLS, CONF_VERIFY, DEFAULT_RESOURCE, DOMAIN, XMPPSubentryType
from .issue import async_deprecate_yaml_issue

_LOGGER = logging.getLogger(__name__)

ATTR_PATH = "path"
ATTR_PATH_TEMPLATE = "path_template"
ATTR_TIMEOUT = "timeout"
ATTR_URL = "url"
ATTR_URL_TEMPLATE = "url_template"
ATTR_VERIFY = "verify"


DEFAULT_CONTENT_TYPE = "application/octet-stream"
XEP_0363_TIMEOUT = 10

PLATFORM_SCHEMA = NOTIFY_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_SENDER): cv.string,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
        probatio.Required(CONF_RECIPIENT): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(CONF_RESOURCE, default=DEFAULT_RESOURCE): cv.string,
        probatio.Optional(CONF_ROOM, default=""): cv.string,
        probatio.Optional(CONF_TLS, default=True): cv.boolean,
        probatio.Optional(CONF_VERIFY, default=True): cv.boolean,
    }
)


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> XmppNotificationService | None:
    """Get the XMPP notification service."""
    if config:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config
        )
        if result.get("type") is FlowResultType.CREATE_ENTRY or (
            result.get("type") is FlowResultType.ABORT
            and result.get("reason") == "already_configured"
        ):
            async_deprecate_yaml_issue(hass, config)
        else:
            async_deprecate_yaml_issue(hass, config, import_success=False)
        return None

    if discovery_info is None:
        return None

    entry: ConfigEntry = discovery_info["entry"]

    # Currently only one groupchat supported in legacy action,
    # additional groupchat subentries are ignored
    room = (
        rooms[0].unique_id
        if (rooms := entry.get_subentries_of_type(XMPPSubentryType.GROUPCHAT))
        and rooms[0].unique_id is not None
        else None
    )

    # Recipients are ignored in legacy action when a groupchat is configured
    recipients = (
        [
            subentry.unique_id
            for subentry in entry.get_subentries_of_type(XMPPSubentryType.CHAT)
            if subentry.unique_id is not None
        ]
        if room is None
        else [entry.data[CONF_SENDER]]
    )

    service = XmppNotificationService(
        entry.data[CONF_SENDER],
        entry.options[CONF_RESOURCE],
        entry.data[CONF_PASSWORD],
        recipients,
        entry.data.get(CONF_TLS, True),
        entry.data.get(CONF_VERIFY, True),
        room,
        hass,
    )
    entry.async_on_unload(service.async_unregister_services)
    return service


class XmppNotificationService(BaseNotificationService):
    """Implement the notification service for XMPP."""

    def __init__(
        self,
        sender: str,
        resource: str,
        password: str,
        recipient: list[str],
        tls: bool,
        verify: bool,
        room: str | None,
        hass: HomeAssistant,
    ) -> None:
        """Initialize the service."""
        self._hass = hass
        self._sender = sender
        self._resource = resource
        self._password = password
        self._recipients = recipient
        self._tls = tls
        self._verify = verify
        self._room = room

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message to a user."""
        title = kwargs.get(NotifyServiceArgument.TITLE, ATTR_TITLE_DEFAULT)
        text = f"{title}: {message}" if title else message
        targets = kwargs.get(NotifyServiceArgument.TARGET, self._recipients)
        data = kwargs.get(NotifyServiceArgument.DATA)
        timeout = data.get(ATTR_TIMEOUT, XEP_0363_TIMEOUT) if data else None

        await async_send_message(
            f"{self._sender}/{self._resource}",
            self._password,
            targets,
            self._tls,
            self._verify,
            self._room,
            self._hass,
            text,
            timeout,
            data,
        )


async def async_send_message(  # noqa: C901
    sender: str,
    password: str,
    recipients: list[str],
    use_tls: bool,
    verify_certificate: bool,
    room: str | None,
    hass: HomeAssistant,
    message: str,
    timeout: float | None = None,
    data: dict[str, Any] | None = None,
):
    """Send a message over XMPP."""

    class SendNotificationBot(slixmpp.ClientXMPP):
        """Service for sending XMPP messages."""

        def __init__(self):
            """Initialize the XMPP bot."""
            super().__init__(sender, password)

            self.loop = hass.loop

            self.enable_starttls = use_tls
            self.enable_direct_tls = use_tls
            self.enable_plaintext = not use_tls
            self["feature_mechanisms"].unencrypted_scram = not use_tls
            self.use_ipv6 = False
            self.add_event_handler("failed_all_auth", self.disconnect_on_login_fail)
            self.add_event_handler("session_start", self.start)

            if room:
                self.register_plugin("xep_0045")  # MUC
            if not verify_certificate:
                self.add_event_handler(
                    "ssl_invalid_cert", self.discard_ssl_invalid_cert
                )
            if data:
                # Init XEPs for image sending
                self.register_plugin("xep_0030")  # OOB dep
                self.register_plugin("xep_0066")  # Out of Band Data
                self.register_plugin("xep_0071")  # XHTML IM
                self.register_plugin("xep_0128")  # Service Discovery
                self.register_plugin("xep_0363")  # HTTP upload

            self.connect()

        async def start(self, event):
            """Start the communication and sends the message."""
            if room:
                _LOGGER.debug("Joining room %s", room)
                await self.plugin["xep_0045"].join_muc_wait(room, sender, seconds=0)
            # Sending image and message independently from each other
            if data:
                await self.send_file(timeout=timeout)
            if message:
                self.send_text_message()

            self.disconnect()

        async def send_file(self, timeout=None):
            """Send file via XMPP.

            Send XMPP file message using OOB (XEP_0066) and
            HTTP Upload (XEP_0363)
            """
            try:
                # Uploading with XEP_0363
                _LOGGER.debug("Timeout set to %ss", timeout)
                url = await self.upload_file(timeout=timeout)

                _LOGGER.debug("Upload success")
                for recipient in recipients:
                    if room:
                        _LOGGER.debug("Sending file to %s", room)
                        message = self.Message(sto=room, stype="groupchat")
                    else:
                        _LOGGER.debug("Sending file to %s", recipient)
                        message = self.Message(sto=recipient, stype="chat")
                    message["body"] = url
                    message["oob"]["url"] = url
                    try:
                        message.send()
                    except (IqError, IqTimeout, XMPPError) as ex:
                        _LOGGER.error("Could not send image message %s", ex)
                    if room:
                        break
            except (IqError, IqTimeout, XMPPError) as ex:
                _LOGGER.error("Upload error, could not send message %s", ex)
            except NotConnectedError as ex:
                _LOGGER.error("Connection error %s", ex)
            except FileTooBig as ex:
                _LOGGER.error("File too big for server, could not upload file %s", ex)
            except UploadServiceNotFound as ex:
                _LOGGER.error("UploadServiceNotFound, could not upload file %s", ex)
            except FileUploadError as ex:
                _LOGGER.error("FileUploadError, could not upload file %s", ex)
            except requests.exceptions.SSLError as ex:
                _LOGGER.error("Cannot establish SSL connection %s", ex)
            except requests.exceptions.ConnectionError as ex:
                _LOGGER.error("Cannot connect to server %s", ex)
            except (
                FileNotFoundError,
                PermissionError,
                IsADirectoryError,
                TimeoutError,
            ) as ex:
                _LOGGER.error("Error reading file %s", ex)
            except FutTimeoutError as ex:
                _LOGGER.error("The server did not respond in time, %s", ex)

        async def upload_file(self, timeout=None):
            """Upload file to XMPP server and return new URL.

            upload a file with XMPP XEP_0363 from a remote URL or a local
            file path and return a URL of that file.
            """
            if TYPE_CHECKING:
                assert data
            if data.get(ATTR_URL_TEMPLATE):
                _LOGGER.debug("Got url template: %s", data[ATTR_URL_TEMPLATE])
                templ = template_helper.Template(data[ATTR_URL_TEMPLATE], hass)
                get_url = template_helper.render_complex(templ, None)
                url = await self.upload_file_from_url(get_url, timeout=timeout)
            elif data.get(ATTR_URL):
                url = await self.upload_file_from_url(data[ATTR_URL], timeout=timeout)
            elif data.get(ATTR_PATH_TEMPLATE):
                _LOGGER.debug("Got path template: %s", data[ATTR_PATH_TEMPLATE])
                templ = template_helper.Template(data[ATTR_PATH_TEMPLATE], hass)
                get_path = template_helper.render_complex(templ, None)
                url = await self.upload_file_from_path(get_path, timeout=timeout)
            elif data.get(ATTR_PATH):
                url = await self.upload_file_from_path(data[ATTR_PATH], timeout=timeout)
            else:
                url = None

            if url is None:
                _LOGGER.error("No path or URL found for file")
                raise FileUploadError("Could not upload file")

            return url

        async def upload_file_from_url(self, url, timeout=None):
            """Upload a file from a URL. Returns a URL.

            uploaded via XEP_0363 and HTTP and returns the resulting URL
            """
            if TYPE_CHECKING:
                assert data
            _LOGGER.debug("Getting file from %s", url)

            def get_url(url):
                """Return result for GET request to url."""
                return requests.get(
                    url, verify=data.get(ATTR_VERIFY, True), timeout=timeout
                )

            result = await hass.async_add_executor_job(get_url, url)

            if result.status_code >= HTTPStatus.BAD_REQUEST:
                _LOGGER.error("Could not load file from %s", url)
                return None

            filesize = len(result.content)

            # we need a file extension, the upload server needs a
            # filename, if none is provided, through the path we guess
            # the extension
            # also setting random filename for privacy
            if data.get(ATTR_PATH):
                # using given path as base for new filename. Don't guess type
                filename = self.get_random_filename(data.get(ATTR_PATH))
            else:
                extension = (
                    mimetypes.guess_extension(result.headers["Content-Type"])
                    or ".unknown"
                )
                _LOGGER.debug("Got %s extension", extension)
                filename = self.get_random_filename(None, extension=extension)

            _LOGGER.debug("Uploading file from URL, %s", filename)

            return await self["xep_0363"].upload_file(
                filename,
                size=filesize,
                input_file=result.content,
                content_type=result.headers["Content-Type"],
                timeout=timeout,
            )

        def _read_upload_file(self, path: str) -> bytes:
            """Read file from path."""
            with open(path, "rb") as upfile:
                _LOGGER.debug("Reading file %s", path)
                return upfile.read()

        async def upload_file_from_path(self, path: str, timeout=None):
            """Upload a file from a local file path via XEP_0363."""
            if TYPE_CHECKING:
                assert data
            _LOGGER.debug("Uploading file from path, %s", path)

            if not hass.config.is_allowed_path(path):
                raise PermissionError("Could not access file. Path not allowed")

            input_file = await hass.async_add_executor_job(self._read_upload_file, path)
            filesize = len(input_file)
            _LOGGER.debug("Filesize is %s bytes", filesize)

            if (content_type := mimetypes.guess_type(path)[0]) is None:
                content_type = DEFAULT_CONTENT_TYPE
            _LOGGER.debug("Content type is %s", content_type)

            # set random filename for privacy
            filename = self.get_random_filename(data.get(ATTR_PATH))
            _LOGGER.debug("Uploading file with random filename %s", filename)

            return await self["xep_0363"].upload_file(
                filename,
                size=filesize,
                input_file=input_file,
                content_type=content_type,
                timeout=timeout,
            )

        def send_text_message(self):
            """Send a text only message to a room or a recipient."""
            try:
                if room:
                    _LOGGER.debug("Sending message to room %s", room)
                    self.send_message(mto=room, mbody=message, mtype="groupchat")
                else:
                    for recipient in recipients:
                        _LOGGER.debug("Sending message to %s", recipient)
                        self.send_message(mto=recipient, mbody=message, mtype="chat")
            except (IqError, IqTimeout, XMPPError) as ex:
                _LOGGER.error("Could not send text message %s", ex)
            except NotConnectedError as ex:
                _LOGGER.error("Connection error %s", ex)

        def get_random_filename(self, filename, extension=None):
            """Return a random filename, leaving the extension intact."""
            if extension is None:
                path = pathlib.Path(filename)
                if path.suffix:
                    extension = "".join(path.suffixes)
                else:
                    extension = ".txt"
            return (
                "".join(random.choice(string.ascii_letters) for i in range(10))
                + extension
            )

        def disconnect_on_login_fail(self, event):
            """Disconnect from the server if credentials are invalid."""
            _LOGGER.warning("Login failed")
            self.disconnect()

        @staticmethod
        def discard_ssl_invalid_cert(event):
            """Do nothing if ssl certificate is invalid."""
            _LOGGER.debug("Ignoring invalid SSL certificate as requested")

    SendNotificationBot()
