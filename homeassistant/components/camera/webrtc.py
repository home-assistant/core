"""Helper for WebRTC support."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import asdict, dataclass, field
from functools import cache, wraps
import logging
from typing import TYPE_CHECKING, Any, override

from mashumaro import MissingField
import probatio
from webrtc_models import RTCConfiguration, RTCIceCandidate, RTCIceCandidateInit

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.ulid import secure_ulid_now

from .const import DATA_COMPONENT, DOMAIN, StreamType
from .helper import get_camera_from_entity_id

if TYPE_CHECKING:
    from . import Camera

_LOGGER = logging.getLogger(__name__)


DATA_WEBRTC_PROVIDERS: HassKey[set[CameraWebRTCProvider]] = HassKey(
    "camera_webrtc_providers"
)

_DATA_WEBRTC_SESSIONS: HassKey[dict[str, _WebRTCClientSession]] = HassKey(
    "camera_webrtc_sessions"
)


_WEBRTC = "WebRTC"
_REOFFER_TIMEOUT = 10

_ERR_REOFFER_REFUSED = "webrtc_reoffer_refused"
_ERR_SESSION_CLOSED = "webrtc_session_closed"


@dataclass(frozen=True)
class WebRTCMessage:
    """Base class for WebRTC messages."""

    @classmethod
    @cache
    def _get_type(cls) -> str:
        _, _, name = cls.__name__.partition(_WEBRTC)
        return name.lower()

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the message."""
        data = asdict(self)
        data["type"] = self._get_type()
        return data


@dataclass(frozen=True)
class WebRTCSession(WebRTCMessage):
    """WebRTC session."""

    session_id: str


@dataclass(frozen=True)
class WebRTCAnswer(WebRTCMessage):
    """WebRTC answer."""

    answer: str


@dataclass(frozen=True)
class WebRTCCandidate(WebRTCMessage):
    """WebRTC candidate."""

    candidate: RTCIceCandidate | RTCIceCandidateInit

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the message."""
        return {
            "type": self._get_type(),
            "candidate": self.candidate.to_dict(),
        }


@dataclass(frozen=True)
class WebRTCError(WebRTCMessage):
    """WebRTC error, which always ends the session."""

    code: str
    message: str


@dataclass(frozen=True)
class WebRTCReofferRefused(WebRTCMessage):
    """The camera did not apply the re-offer and the session continues unchanged.

    Only valid as the reply to a re-offer. Send WebRTCError if the camera may
    have applied the re-offer or if the session no longer exists.
    """

    message: str


type WebRTCSendMessage = Callable[[WebRTCMessage], None]


@dataclass(frozen=True, kw_only=True)
class WebRTCProviderConfig:
    """Configuration of a WebRTC provider."""

    supports_reoffer: bool = False


@dataclass(kw_only=True)
class WebRTCClientConfiguration:
    """WebRTC configuration for the client.

    Not part of the spec, but required to configure client.
    """

    configuration: RTCConfiguration = field(default_factory=RTCConfiguration)
    data_channel: str | None = None

    def to_frontend_dict(self) -> dict[str, Any]:
        """Return a dict that can be used by the frontend."""
        data: dict[str, Any] = {
            "configuration": self.configuration.to_dict(),
        }
        if self.data_channel is not None:
            data["dataChannel"] = self.data_channel
        return data


class _WebRTCReofferError(HomeAssistantError):
    """A re-offer without an answer.

    The code only tells the client whether the session is still running, and the
    translation key tells the reason.
    """

    def __init__(self, code: str, translation_key: str | None = None) -> None:
        """Initialize the error."""
        super().__init__(
            translation_domain=DOMAIN, translation_key=translation_key or code
        )
        self.code = code


class _WebRTCClientSession:
    """A session opened by a frontend client.

    Matches the answers to the offers, as cameras do not say which offer an
    answer belongs to. Only one offer may be unanswered at a time (RFC 3264
    section 4).
    """

    def __init__(
        self,
        camera: Camera,
        connection: websocket_api.ActiveConnection,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Initialize for a session whose first offer is still unanswered."""
        self.camera = camera
        self.connection = connection
        self._session_id = session_id
        self._send_message = send_message
        self._answered = False
        self._ended = False
        self._camera_closed = False
        self._reoffer: asyncio.Future[str] | None = None
        self._reoffer_tasks: set[asyncio.Task[None]] = set()

    @callback
    def async_send_message(self, message: WebRTCMessage) -> None:
        """Relay a message to the client, except for the reply to a re-offer."""
        match message:
            case WebRTCAnswer():
                self._answered = True
                if reoffer := self._async_pop_reoffer():
                    reoffer.set_result(message.answer)
                    return
            case WebRTCReofferRefused():
                if reoffer := self._async_pop_reoffer():
                    _LOGGER.debug("WebRTC re-offer refused: %s", message.message)
                    reoffer.set_exception(_WebRTCReofferError(_ERR_REOFFER_REFUSED))
                return
            case WebRTCError():
                self._ended = True
                self._send_message(message)
                if self._reoffer:
                    self.async_close()
                return
        self._send_message(message)

    async def async_reoffer(self, offer_sdp: str) -> str:
        """Forward a re-offer to the camera and return its answer."""
        if self._ended:
            raise _WebRTCReofferError(_ERR_SESSION_CLOSED)
        if not self._answered or self._reoffer:
            raise _WebRTCReofferError(_ERR_REOFFER_REFUSED, "webrtc_reoffer_pending")
        reoffer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._reoffer = reoffer
        task = self.camera.hass.async_create_background_task(
            self._async_forward_reoffer(offer_sdp, reoffer),
            f"camera webrtc re-offer {self.camera.entity_id}",
        )
        # The camera can answer before its call returns, so calls can overlap
        self._reoffer_tasks.add(task)
        task.add_done_callback(self._reoffer_tasks.discard)
        await asyncio.wait({reoffer}, timeout=_REOFFER_TIMEOUT)
        if not reoffer.done():
            self._async_fail_reoffer("The camera did not answer the re-offer in time")
        return reoffer.result()

    @callback
    def async_close(self) -> None:
        """Close the session on the camera and fail an open re-offer."""
        self._ended = True
        if reoffer := self._async_pop_reoffer():
            reoffer.set_exception(_WebRTCReofferError(_ERR_SESSION_CLOSED))
        # The camera can end the session while it handles the re-offer
        for task in self._reoffer_tasks - {asyncio.current_task()}:
            task.cancel()
        if not self._camera_closed:
            self._camera_closed = True
            self.camera.close_webrtc_session(self._session_id)

    async def _async_forward_reoffer(
        self, offer_sdp: str, reoffer: asyncio.Future[str]
    ) -> None:
        try:
            await self.camera.async_handle_webrtc_reoffer(
                offer_sdp, self._session_id, self.async_send_message
            )
        except HomeAssistantError as err:
            _LOGGER.error("Error handling WebRTC re-offer: %s", err)
            error = str(err)
        except Exception:
            _LOGGER.exception("Unexpected error handling WebRTC re-offer")
            error = "Unexpected error"
        else:
            return
        # The camera can fail after its answer, which still counts
        if self._reoffer is reoffer:
            self._async_fail_reoffer(error)

    @callback
    def _async_fail_reoffer(self, error: str) -> None:
        """End the session, as the camera may have applied the re-offer."""
        self.async_send_message(WebRTCError("webrtc_reoffer_failed", error))

    @callback
    def _async_pop_reoffer(self) -> asyncio.Future[str] | None:
        """Return the open re-offer, which is not open anymore."""
        reoffer, self._reoffer = self._reoffer, None
        return reoffer


class CameraWebRTCProvider(ABC):
    """WebRTC provider."""

    @property
    @abstractmethod
    def domain(self) -> str:
        """Return the integration domain of the provider."""

    @callback
    @abstractmethod
    def async_is_supported(self, stream_source: str) -> bool:
        """Determine if the provider supports the stream source."""

    @abstractmethod
    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Handle the WebRTC offer and return the answer via the provided callback."""

    @abstractmethod
    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Handle the WebRTC candidate."""

    @property
    def config(self) -> WebRTCProviderConfig:
        """Return the configuration of the provider."""
        return WebRTCProviderConfig()

    async def async_handle_webrtc_reoffer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Handle a WebRTC re-offer for an existing session.

        Only called if the config of the provider supports it. See
        Camera.async_handle_webrtc_reoffer for how to reply.
        """
        raise HomeAssistantError("WebRTC re-offer is not supported")

    @callback
    def async_close_session(self, session_id: str) -> None:
        """Close the session."""
        return  # This is an optional method so we need a default here.

    async def async_get_image(
        self,
        camera: Camera,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        """Get an image from the camera."""
        return None

    async def async_register_camera(self, camera: Camera) -> None:
        """Will be called when the provider is registered for a camera."""
        return  # This is an optional method so we need a default here.

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Will be called when the provider is unregistered for a camera."""
        return  # This is an optional method so we need a default here.

    async def async_on_camera_prefs_update(self, camera: Camera) -> None:
        """Will be called when the camera preferences are updated."""
        return  # This is an optional method so we need a default here.


@callback
def async_register_webrtc_provider(
    hass: HomeAssistant,
    provider: CameraWebRTCProvider,
) -> Callable[[], None]:
    """Register a WebRTC provider.

    The first provider to satisfy the offer will be used.
    """
    if DOMAIN not in hass.data:
        raise ValueError("Unexpected state, camera not loaded")

    providers = hass.data.setdefault(DATA_WEBRTC_PROVIDERS, set())

    @callback
    def remove_provider() -> None:
        providers.remove(provider)
        hass.async_create_task(_async_refresh_providers(hass))

    if provider in providers:
        raise ValueError("Provider already registered")

    providers.add(provider)
    hass.async_create_task(_async_refresh_providers(hass))
    return remove_provider


async def _async_refresh_providers(hass: HomeAssistant) -> None:
    """Check all cameras for any state changes for registered providers."""
    component = hass.data[DATA_COMPONENT]
    await asyncio.gather(
        *(camera.async_refresh_providers() for camera in component.entities)
    )


type WsCommandWithCamera = Callable[
    [websocket_api.ActiveConnection, dict[str, Any], Camera],
    Awaitable[None],
]


def require_webrtc_support(
    error_code: str,
) -> Callable[[WsCommandWithCamera], websocket_api.AsyncWebSocketCommandHandler]:
    """Validate that the camera supports WebRTC."""

    def decorate(
        func: WsCommandWithCamera,
    ) -> websocket_api.AsyncWebSocketCommandHandler:
        """Decorate func."""

        @wraps(func)
        async def validate(
            hass: HomeAssistant,
            connection: websocket_api.ActiveConnection,
            msg: dict[str, Any],
        ) -> None:
            """Validate that the camera supports WebRTC."""
            entity_id = msg["entity_id"]
            camera = get_camera_from_entity_id(hass, entity_id)
            if StreamType.WEB_RTC not in (
                stream_types := camera.camera_capabilities.frontend_stream_types
            ):
                connection.send_error(
                    msg["id"],
                    error_code,
                    (
                        "Camera does not support WebRTC,"
                        f" frontend_stream_types={stream_types}"
                    ),
                )
                return

            await func(connection, msg, camera)

        return validate

    return decorate


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "camera/webrtc/offer",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("offer"): str,
    }
)
@websocket_api.async_response
@require_webrtc_support("webrtc_offer_failed")
async def ws_webrtc_offer(
    connection: websocket_api.ActiveConnection, msg: dict[str, Any], camera: Camera
) -> None:
    """Handle the signal path for a WebRTC stream.

    This signal path is used to route the offer created by the client to the
    camera device through the integration for negotiation on initial setup.
    The ws endpoint returns a subscription id, where ice candidates and the
    final answer will be returned.
    The actual streaming is handled entirely between the client and camera device.

    Async friendly.
    """
    offer = msg["offer"]
    session_id = secure_ulid_now()
    sessions = camera.hass.data.setdefault(_DATA_WEBRTC_SESSIONS, {})

    @callback
    def send_message(message: WebRTCMessage) -> None:
        """Push a value to websocket."""
        connection.send_message(
            websocket_api.event_message(
                msg["id"],
                message.as_dict(),
            )
        )

    sessions[session_id] = session = _WebRTCClientSession(
        camera, connection, session_id, send_message
    )

    @callback
    def close_session() -> None:
        """Close the session when the client unsubscribes."""
        sessions.pop(session_id, None)
        session.async_close()

    connection.subscriptions[msg["id"]] = close_session
    connection.send_message(websocket_api.result_message(msg["id"]))
    session.async_send_message(WebRTCSession(session_id))

    try:
        await camera.async_handle_async_webrtc_offer(
            offer, session_id, session.async_send_message
        )
    except HomeAssistantError as ex:
        _LOGGER.error("Error handling WebRTC offer: %s", ex)
        session.async_send_message(
            WebRTCError(
                "webrtc_offer_failed",
                str(ex),
            )
        )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "camera/webrtc/get_client_config",
        probatio.Required("entity_id"): cv.entity_id,
    }
)
@websocket_api.async_response
@require_webrtc_support("webrtc_get_client_config_failed")
async def ws_get_client_config(
    connection: websocket_api.ActiveConnection, msg: dict[str, Any], camera: Camera
) -> None:
    """Handle get WebRTC client config websocket command."""
    config = camera.async_get_webrtc_client_configuration().to_frontend_dict()
    connection.send_result(
        msg["id"],
        config,
    )


def _parse_webrtc_candidate_init(value: Any) -> RTCIceCandidateInit:
    """Validate and parse a WebRTCCandidateInit dict."""
    try:
        return RTCIceCandidateInit.from_dict(value)
    except (MissingField, ValueError) as ex:
        raise probatio.Invalid(str(ex)) from ex


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "camera/webrtc/candidate",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("session_id"): str,
        probatio.Required("candidate"): _parse_webrtc_candidate_init,
    }
)
@websocket_api.async_response
@require_webrtc_support("webrtc_candidate_failed")
async def ws_candidate(
    connection: websocket_api.ActiveConnection, msg: dict[str, Any], camera: Camera
) -> None:
    """Handle WebRTC candidate websocket command."""
    await camera.async_on_webrtc_candidate(msg["session_id"], msg["candidate"])
    connection.send_message(websocket_api.result_message(msg["id"]))


async def _async_reoffer(
    connection: websocket_api.ActiveConnection,
    camera: Camera,
    session: _WebRTCClientSession | None,
    offer_sdp: str,
) -> str:
    """Send a re-offer if the connection opened the session and return the answer."""
    if (
        session is None
        or session.camera is not camera
        or session.connection is not connection
    ):
        raise _WebRTCReofferError(_ERR_SESSION_CLOSED)
    if not camera.camera_capabilities.webrtc_reoffer:
        raise _WebRTCReofferError(_ERR_REOFFER_REFUSED, "webrtc_reoffer_not_supported")
    return await session.async_reoffer(offer_sdp)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "camera/webrtc/reoffer",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("session_id"): str,
        probatio.Required("offer"): str,
    }
)
@websocket_api.async_response
async def ws_reoffer(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle WebRTC re-offer websocket command."""
    camera = get_camera_from_entity_id(hass, msg["entity_id"])
    session = hass.data.get(_DATA_WEBRTC_SESSIONS, {}).get(msg["session_id"])
    try:
        answer = await _async_reoffer(connection, camera, session, msg["offer"])
    except _WebRTCReofferError as err:
        connection.send_error(
            msg["id"],
            err.code,
            str(err),
            translation_key=err.translation_key,
            translation_domain=err.translation_domain,
        )
        return
    connection.send_result(msg["id"], {"answer": answer})


@callback
def async_register_ws(hass: HomeAssistant) -> None:
    """Register camera webrtc ws endpoints."""

    websocket_api.async_register_command(hass, ws_webrtc_offer)
    websocket_api.async_register_command(hass, ws_get_client_config)
    websocket_api.async_register_command(hass, ws_candidate)
    websocket_api.async_register_command(hass, ws_reoffer)


async def async_get_supported_provider(
    hass: HomeAssistant, camera: Camera
) -> CameraWebRTCProvider | None:
    """Return the first supported provider for the camera."""
    providers = hass.data.get(DATA_WEBRTC_PROVIDERS)
    if not providers or not (stream_source := await camera.stream_source()):
        return None

    for provider in providers:
        if provider.async_is_supported(stream_source):
            return provider

    return None


async def async_call_webrtc_provider(
    coro: Coroutine[Any, Any, None], description: str, entity_id: str
) -> None:
    """Await a WebRTC provider callback without letting exceptions propagate.

    Provider callbacks can do I/O and must not break camera setup or removal.
    """
    try:
        await coro
    except HomeAssistantError as ex:
        _LOGGER.error("Error %s %s: %s", description, entity_id, ex)
    except Exception:
        _LOGGER.exception("Unexpected error %s %s", description, entity_id)
