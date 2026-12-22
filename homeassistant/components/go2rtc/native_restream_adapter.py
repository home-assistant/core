"""Adapt Ring live view to a managed go2rtc restream."""

from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCMessage,
    get_camera_from_entity_id,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import _DATA_GO2RTC
from .const import HA_MANAGED_RTSP_PORT, HA_MANAGED_URL
from .native_restream import NativeWebRTCRestream, RestreamError, Signal


async def async_create_ring_restream(
    hass: HomeAssistant, entity_id: str
) -> NativeWebRTCRestream | None:
    """Acquire one RTSP lease for a Ring camera's native live stream."""
    config = hass.data.get(_DATA_GO2RTC)
    if config is None or config.url != HA_MANAGED_URL:
        return None

    camera = get_camera_from_entity_id(hass, entity_id)
    if (
        camera.platform.platform_name != "ring"
        or not camera.available
        or not (camera.supported_features & CameraEntityFeature.STREAM)
    ):
        return None

    async def offer(sdp: str, session_id: str, emit: Signal) -> None:
        """Reuse the camera's existing native Ring WebRTC implementation."""

        def send(message: WebRTCMessage) -> None:
            match message:
                case WebRTCAnswer():
                    emit("answer", message.answer)
                case WebRTCCandidate():
                    emit("candidate", message.candidate.candidate)
                case WebRTCError():
                    emit("error", "Camera signaling failed")

        try:
            await camera.async_handle_async_webrtc_offer(sdp, session_id, send)
        except HomeAssistantError as err:
            raise RestreamError("Camera rejected the offer") from err

    async def candidate(session_id: str, value: str, mline_index: int) -> None:
        """Forward ICE using the media index from the bundled offer."""
        try:
            await camera.async_on_webrtc_candidate(
                session_id, RTCIceCandidateInit(value, sdp_m_line_index=mline_index)
            )
        except HomeAssistantError as err:
            raise RestreamError("Camera rejected the candidate") from err

    try:
        return await NativeWebRTCRestream(
            api_session=config.session,
            api_url=config.url,
            rtsp_port=HA_MANAGED_RTSP_PORT,
            offer=offer,
            candidate=candidate,
            close_session=camera.close_webrtc_session,
        ).start()
    except RestreamError as err:
        raise HomeAssistantError(str(err)) from err
