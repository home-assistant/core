"""Component providing support to the Ring Door Bell camera."""

from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
import shlex
from typing import Any, Generic, override

from aiohttp import web
from haffmpeg.camera import CameraMjpeg
from ring_doorbell import AuthenticationError, RingDoorBell, RingError, RingOther
from ring_doorbell.webrtcstream import RingWebRtcMessage
from webrtc_models import RTCIceCandidateInit

from homeassistant.components import ffmpeg
from homeassistant.components.camera import (
    Camera,
    CameraEntityCapabilities,
    CameraEntityDescription,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_aiohttp_proxy_stream
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import RingConfigEntry, RingDataCoordinator, get_last_ready_recording
from .entity import RingDeviceT, RingEntity, exception_wrap

# Coordinator is used to centralize the data updates
# Actions restricted to 1 at a time
PARALLEL_UPDATES = 1

FORCE_REFRESH_INTERVAL = timedelta(minutes=3)
MOTION_DETECTION_CAPABILITY = "motion_detection"

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class RingCameraEntityDescription(CameraEntityDescription, Generic[RingDeviceT]):  # noqa: UP046
    """Base class for event entity description."""

    exists_fn: Callable[[RingDoorBell | RingOther], bool]
    live_stream: bool
    motion_detection: bool


CAMERA_DESCRIPTIONS: tuple[RingCameraEntityDescription, ...] = (
    RingCameraEntityDescription(
        key="live_view",
        translation_key="live_view",
        exists_fn=lambda _: True,
        live_stream=True,
        motion_detection=False,
    ),
    RingCameraEntityDescription(
        key="last_recording",
        translation_key="last_recording",
        entity_registry_enabled_default=False,
        exists_fn=lambda camera: (
            isinstance(camera, RingDoorBell) and camera.has_subscription
        ),
        live_stream=False,
        motion_detection=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RingConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Ring Door Bell and StickUp Camera."""
    ring_data = entry.runtime_data
    devices_coordinator = ring_data.devices_coordinator
    ffmpeg_manager = ffmpeg.get_ffmpeg_manager(hass)

    cams = [
        RingCam(camera, devices_coordinator, description, ffmpeg_manager=ffmpeg_manager)
        for description in CAMERA_DESCRIPTIONS
        for camera in ring_data.devices.live_view_devices
        if description.exists_fn(camera)
    ]

    async_add_entities(cams)


class RingCam(RingEntity[RingDoorBell | RingOther], Camera):
    """An implementation of a Ring Door Bell camera."""

    entity_description: RingCameraEntityDescription

    def __init__(
        self,
        device: RingDoorBell | RingOther,
        coordinator: RingDataCoordinator,
        description: RingCameraEntityDescription,
        *,
        ffmpeg_manager: ffmpeg.FFmpegManager,
    ) -> None:
        """Initialize a Ring Door Bell camera."""
        super().__init__(device, coordinator)
        self.entity_description = description
        Camera.__init__(self)
        self._ffmpeg_manager = ffmpeg_manager
        self._last_event: dict[str, Any] | None = None
        self._last_video_id: int | None = None
        self._video_url: str | None = None
        self._images: dict[tuple[int | None, int | None], bytes] = {}
        self._expires_at = dt_util.utcnow() - FORCE_REFRESH_INTERVAL
        self._attr_unique_id = f"{device.id}-{description.key}"
        if (
            description.motion_detection
            and isinstance(device, RingDoorBell)
            and device.has_capability(MOTION_DETECTION_CAPABILITY)
        ):
            self._attr_motion_detection_enabled = device.motion_detection
        if description.live_stream:
            self._attr_supported_features |= CameraEntityFeature.STREAM
            # Ring live view sessions are full duplex: the camera plays the
            # audio track the client sends on the WebRTC connection.
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(
                two_way_audio=True
            )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Call update method."""
        self._device = self._get_coordinator_data().get_live_view_device(
            self._device.device_api_id
        )

        history_data = self._device.last_history
        if (
            isinstance(self._device, RingDoorBell)
            and history_data
            and self._device.has_subscription
        ):
            self._last_event = get_last_ready_recording(history_data) or history_data[0]
            # will call async_update to update the attributes and get the
            # video url from the api
            self.async_schedule_update_ha_state(True)
        else:
            self._last_event = None
            self._last_video_id = None
            self._video_url = None
            self._images = {}
            self._expires_at = dt_util.utcnow()
            self.async_write_ha_state()

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        if isinstance(self._device, RingOther):
            return {}
        attributes = {
            "video_url": self._video_url,
            "last_video_id": self._last_video_id,
        }
        if not self.entity_description.live_stream and self._last_video_id is not None:
            # Ring IDs can exceed the safe integer range of JavaScript clients.
            attributes["recording_id"] = str(self._last_video_id)
        return attributes

    async def async_get_recording_frame(
        self, recording_id: str, offset_ms: int
    ) -> dict[str, str]:
        """Get a JPEG at the requested offset in the current recording."""
        if self.entity_description.live_stream:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_recording_camera"
            )
        if not self._video_url or recording_id != str(self._last_video_id):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="recording_unavailable"
            )

        image = await ffmpeg.async_get_image(
            self.hass,
            shlex.join(["-ss", f"{offset_ms}ms", "-i", self._video_url]),
        )
        if not self._last_event or str(self._last_event["id"]) != recording_id:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="recording_unavailable"
            )
        if not image:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="frame_unavailable"
            )
        return {"image": b64encode(image).decode("ascii")}

    @override
    @exception_wrap
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        if self.entity_description.live_stream:
            try:
                # Leave time to extract a recording frame if Ring has no snapshot.
                snapshot = await self._device.async_take_snapshot(max_wait=3)
            except AuthenticationError:
                raise
            except RingError, TimeoutError:
                if not self._video_url:
                    raise
            else:
                if snapshot or not self._video_url:
                    return snapshot

        if self._video_url is None:
            if not self._device.has_subscription:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="no_subscription",
                )
            return None

        key = (width, height)
        if not (image := self._images.get(key)):
            image = await ffmpeg.async_get_image(
                self.hass,
                self._video_url,
                width=width,
                height=height,
            )

            if image:
                self._images[key] = image

        return image

    @override
    async def handle_async_mjpeg_stream(
        self, request: web.Request
    ) -> web.StreamResponse | None:
        """Generate an HTTP MJPEG stream from the camera."""
        if self._video_url is None:
            return None

        stream = CameraMjpeg(self._ffmpeg_manager.binary)
        await stream.open_camera(self._video_url)

        try:
            stream_reader = await stream.get_reader()
            return await async_aiohttp_proxy_stream(
                self.hass,
                request,
                stream_reader,
                self._ffmpeg_manager.ffmpeg_stream_content_type,
            )
        finally:
            await stream.close()

    @override
    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Return the source of the stream."""

        def message_wrapper(ring_message: RingWebRtcMessage) -> None:
            if ring_message.error_code:
                msg = ring_message.error_message or ""
                send_message(WebRTCError(ring_message.error_code, msg))
            elif ring_message.answer:
                send_message(WebRTCAnswer(ring_message.answer))
            elif ring_message.candidate:
                send_message(
                    WebRTCCandidate(
                        RTCIceCandidateInit(
                            ring_message.candidate,
                            sdp_m_line_index=ring_message.sdp_m_line_index or 0,
                        )
                    )
                )

        return await self._device.generate_async_webrtc_stream(
            offer_sdp, session_id, message_wrapper, keep_alive_timeout=None
        )

    @override
    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Handle a WebRTC candidate."""
        if candidate.sdp_m_line_index is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="sdp_m_line_index_required",
                translation_placeholders={
                    "device": self._device.name,
                },
            )
        await self._device.on_webrtc_candidate(
            session_id, candidate.candidate, candidate.sdp_m_line_index
        )

    @callback
    @override
    def close_webrtc_session(self, session_id: str) -> None:
        """Close a WebRTC session."""
        self._device.sync_close_webrtc_stream(session_id)

    @override
    async def async_update(self) -> None:
        """Update camera entity and refresh attributes."""
        if not isinstance(self._device, RingDoorBell):
            return
        if (
            self._device.has_capability(MOTION_DETECTION_CAPABILITY)
            and self._attr_motion_detection_enabled != self._device.motion_detection
        ):
            self._attr_motion_detection_enabled = self._device.motion_detection
            self.async_write_ha_state()

        while self._last_event:
            if (self._last_event.get("recording") or {}).get("status") != "ready":
                return

            event_id = self._last_event["id"]
            utcnow = dt_util.utcnow()
            if self._last_video_id == event_id and utcnow <= self._expires_at:
                return

            video_url = await self._async_get_video(self._device, event_id)
            # Home Assistant skips overlapping updates, so follow a newer event here.
            if not self._last_event or self._last_event["id"] != event_id:
                continue

            if self._last_video_id != event_id:
                self._images = {}
            self._video_url = video_url
            self._last_video_id = event_id
            self._expires_at = FORCE_REFRESH_INTERVAL + utcnow
            return

    @exception_wrap
    async def _async_get_video(self, device: RingDoorBell, event_id: int) -> str | None:
        return await device.async_recording_url(event_id)

    @exception_wrap
    async def _async_set_motion_detection_enabled(self, new_state: bool) -> None:
        if not isinstance(
            self._device, RingDoorBell
        ) or not self._device.has_capability(MOTION_DETECTION_CAPABILITY):
            _LOGGER.error(
                "Entity %s does not have motion detection capability", self.entity_id
            )
            return

        await self._device.async_set_motion_detection(new_state)
        self._attr_motion_detection_enabled = new_state
        self.async_write_ha_state()

    @override
    async def async_enable_motion_detection(self) -> None:
        """Enable motion detection in the camera."""
        await self._async_set_motion_detection_enabled(True)

    @override
    async def async_disable_motion_detection(self) -> None:
        """Disable motion detection in camera."""
        await self._async_set_motion_detection_enabled(False)
