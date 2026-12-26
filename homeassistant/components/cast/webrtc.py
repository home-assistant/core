"""Stream a camera to the Home Assistant Cast receiver over WebRTC.

The default media receiver can't run WebRTC. The Home Assistant media receiver
is a web page, so it can open a WebRTC peer connection. Signalling goes over the
Cast custom namespace `WEBRTC_NAMESPACE`, so the receiver never needs to reach
Home Assistant over HTTP(S). Media flows directly between the camera provider
(for example go2rtc) and the Cast device.

Every message is a JSON object with a `type` and the `session_id` of the stream.

Home Assistant sends:

* `start`: `configuration` (an `RTCConfiguration`) and optionally `dataChannel`,
  the label of a data channel the receiver has to create. The receiver answers
  with an `offer` and its candidates.
* `answer`: `answer`, the SDP of the camera's answer.
* `candidate`: `candidate`, an ICE candidate of the camera.
* `error`: `code` and `message`, the camera could not start the stream.
* `pause`: the receiver stops showing the picture. The stream keeps flowing.
* `play`: the receiver shows the live picture again.

The receiver sends:

* `offer`: `sdp`.
* `candidate`: `candidate`, an ICE candidate of the receiver.
* `playing`: the first video frame is shown.
* `failed`: `reason`, the stream failed and the receiver ended it. The reason is
  `media_loaded` when another sender loaded media on the receiver.
"""

import asyncio
from collections.abc import Callable
import logging
from typing import Any, Final, override

from mashumaro.exceptions import MissingField
from pychromecast.controllers import BaseController
from pychromecast.error import PyChromecastError
from pychromecast.generated.cast_channel_pb2 import CastMessage  # pylint: disable=no-name-in-module
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import Camera, WebRTCError, WebRTCMessage
from homeassistant.const import CAST_APP_ID_HOMEASSISTANT_MEDIA
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.ulid import secure_ulid_now

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Cast namespace of the Home Assistant receiver for WebRTC camera streams.
WEBRTC_NAMESPACE: Final = "urn:x-cast:io.home-assistant.webrtc"

# Seconds from launching the receiver until it shows the first video frame.
START_TIMEOUT = 15


class CastWebRTCController(BaseController):
    """Relay WebRTC signalling between a camera and the Cast receiver.

    One controller is one stream. Messages from the receiver arrive on the
    pychromecast thread and are handed to the event loop. Messages to the
    receiver are sent in order from the loop.
    """

    def __init__(
        self, hass: HomeAssistant, camera: Camera, on_update: Callable[[], None]
    ) -> None:
        """Initialize the controller.

        `on_update` is called when the stream starts playing or ends.
        """
        super().__init__(WEBRTC_NAMESPACE, CAST_APP_ID_HOMEASSISTANT_MEDIA)
        self._hass = hass
        self._camera = camera
        self._on_update = on_update
        self._playing = False
        self._paused = False
        self._session_id = secure_ulid_now()
        self._started = False
        self._closed = False
        # Set once the stream is playing or failed, with the error if it failed.
        self._finished = asyncio.Event()
        self._error: HomeAssistantError | None = None
        self._send_lock = asyncio.Lock()
        # Set when the receiver or its connection failed, not the camera or the user.
        self.device_failed = False
        self._camera_failed = False
        self._replaced = False

    @property
    def is_streaming(self) -> bool:
        """Return if the receiver is showing the camera."""
        return self._playing and not self._closed

    @property
    def is_paused(self) -> bool:
        """Return if the receiver is paused on a camera."""
        return self._paused and self.is_streaming

    def set_paused(self, paused: bool) -> None:
        """Pause or resume the picture on the receiver (executor)."""
        self._send(
            {"type": "pause" if paused else "play", "session_id": self._session_id}
        )
        self._paused = paused
        self._hass.loop.call_soon_threadsafe(self._on_update)

    def start(self) -> None:
        """Start the stream, launching the receiver first if needed (executor)."""
        if self._replaced:
            return  # Launching now would take the device from the newer stream.
        if self.is_active:
            self._hass.loop.call_soon_threadsafe(self.async_start)
        else:
            self.launch(callback_function=self._launched)

    @override
    def channel_connected(self) -> None:
        """Start the stream once the receiver is up (pychromecast thread).

        pychromecast only reports a channel for a namespace the running app
        declares, so a receiver without WebRTC support never gets here.
        """
        self._hass.loop.call_soon_threadsafe(self.async_start)

    def _launched(self, success: bool, _response: dict | None) -> None:
        """Stop when the receiver can't be launched (any thread)."""
        if not success:
            self.device_failed = True
            self._hass.loop.call_soon_threadsafe(self._close, "launch failed")

    @override
    def channel_disconnected(self) -> None:
        """Stop when the receiver app goes away (pychromecast thread)."""
        self._hass.loop.call_soon_threadsafe(self._close, "receiver closed")

    @override
    def unregistered(self) -> None:
        """Stop when the controller is replaced (any thread).

        A newer stream took over, so a caller still waiting is not a failure,
        and the entity is left to the newer stream to update.
        """
        super().unregistered()
        self._replaced = True
        self._hass.loop.call_soon_threadsafe(self._close, None)

    @override
    def receive_message(self, _message: CastMessage, data: dict) -> bool:
        """Handle a message from the receiver (pychromecast thread)."""
        handlers = {
            "offer": self._async_offer,
            "candidate": self._async_candidate,
            "playing": self._async_playing,
            "failed": self._async_failed,
        }
        if (handler := handlers.get(data.get("type", ""))) is None:
            return False
        if data.get("session_id") == self._session_id:
            self._hass.create_task(handler(data))
        return True

    @callback
    def async_start(self) -> None:
        """Ask the receiver to open its peer connection."""
        if self._started:
            return
        self._started = True
        config = self._camera.async_get_webrtc_client_configuration()
        self._hass.async_create_task(
            self._async_send({"type": "start", **config.to_frontend_dict()}),
            eager_start=True,
        )

    async def async_wait_playing(self) -> None:
        """Wait for the first video frame, raise if the stream can't start."""
        try:
            async with asyncio.timeout(START_TIMEOUT):
                await self._finished.wait()
        except TimeoutError:
            self.device_failed = not self._camera_failed
            self._close("timeout")
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="webrtc_timeout"
            ) from None
        if self._error is not None:
            raise self._error

    @callback
    def _close(self, reason: str | None) -> None:
        """End the stream.

        A caller that is still waiting for it fails with `reason`, or just
        stops waiting if there is none.
        """
        if self._closed:
            return
        self._closed = True
        self._camera.close_webrtc_session(self._session_id)
        if reason is None:
            self._finished.set()
            return
        self._fail(reason)
        self._on_update()

    @callback
    def _fail(self, reason: str) -> None:
        """Fail a caller that is still waiting for the stream to start."""
        if self._finished.is_set():
            return
        _LOGGER.debug("Cast device could not show the camera stream: %s", reason)
        self._error = HomeAssistantError(
            translation_domain=DOMAIN, translation_key="webrtc_failed"
        )
        self._finished.set()

    async def _async_offer(self, data: dict) -> None:
        """Pass the receiver's offer to the camera."""
        if self._closed:
            return
        if not isinstance(sdp := data.get("sdp"), str):
            self._fail("the receiver sent an offer without SDP")
            return
        try:
            await self._camera.async_handle_async_webrtc_offer(
                sdp, self._session_id, self._on_camera_message
            )
        except HomeAssistantError as err:
            self._on_camera_message(WebRTCError("webrtc_offer_failed", str(err)))

    async def _async_candidate(self, data: dict) -> None:
        """Pass an ICE candidate from the receiver to the camera."""
        try:
            candidate = RTCIceCandidateInit.from_dict(data["candidate"])
        except (KeyError, MissingField, ValueError) as err:
            _LOGGER.debug(
                "Ignoring invalid WebRTC candidate from Cast receiver: %s", err
            )
            return
        try:
            await self._camera.async_on_webrtc_candidate(self._session_id, candidate)
        except HomeAssistantError as err:
            _LOGGER.debug("Ignoring WebRTC candidate from Cast receiver: %s", err)

    async def _async_playing(self, _data: dict) -> None:
        """The receiver shows the first video frame."""
        if self._closed:
            return
        self._playing = True
        self._finished.set()
        self._on_update()

    async def _async_failed(self, data: dict) -> None:
        """The receiver lost the stream: end the camera session too."""
        reason = str(data.get("reason", "unknown"))
        _LOGGER.debug("Cast receiver lost the camera stream: %s", reason)
        # Another sender loading media is not a problem of the device.
        self.device_failed = reason != "media_loaded"
        self._close(reason)

    @callback
    def _on_camera_message(self, message: WebRTCMessage) -> None:
        """Forward an answer, candidate or error from the camera to the receiver."""
        self._hass.async_create_task(self._async_forward(message), eager_start=True)

    async def _async_forward(self, message: WebRTCMessage) -> None:
        """Send a message of the camera, and fail the stream after an error."""
        if isinstance(message, WebRTCError):
            # Set before sending, so a slow send can't make this a device failure.
            self._camera_failed = True
        await self._async_send(message.as_dict())
        if isinstance(message, WebRTCError):
            # Only now, as failing makes the caller unregister the controller.
            self._fail(message.message)

    async def _async_send(self, data: dict[str, Any]) -> None:
        """Send a message to the receiver, in order."""
        async with self._send_lock:
            if self._closed:
                return
            try:
                await self._hass.async_add_executor_job(
                    self._send, {**data, "session_id": self._session_id}
                )
            except PyChromecastError as err:
                self._fail(str(err))

    def _send(self, data: dict[str, Any]) -> None:
        """Send a message (executor thread)."""
        if (send := self._message_func) is None:
            # Unregistered by the pychromecast thread, `_close` is on its way.
            return
        send(self.namespace, data)
