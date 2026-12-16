"""WebRTC signaling for streaming cameras to Google Assistant devices."""

import asyncio
from dataclasses import dataclass
from http import HTTPStatus
import logging
import secrets

from aiohttp import web
from webrtc_models import RTCIceCandidateInit

from homeassistant.components import camera
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.ulid import secure_ulid_now

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SIGNALING_URL = "/api/google_assistant/camera_stream/{token}"

# Google doesn't support trickle ICE, so the answer must include all candidates.
RTC_ANSWER_TIMEOUT = 10
RTC_CANDIDATE_GATHERING_TIMEOUT = 2

SIGNALING_TIMEOUT = 60
RTC_MAX_SESSION_DURATION = 3600


@dataclass
class _SignalingSession:
    """A camera stream requested by Google, identified by its signaling token."""

    entity_id: str
    cancel_expiry: CALLBACK_TYPE
    session_id: str | None = None


DATA_SIGNALING_SESSIONS: HassKey[dict[str, _SignalingSession]] = HassKey(
    f"{DOMAIN}_camera_signaling_sessions"
)


@callback
def async_create_signaling_path(hass: HomeAssistant, entity_id: str) -> str:
    """Create a signaling session for a camera and return its URL path."""
    if (sessions := hass.data.get(DATA_SIGNALING_SESSIONS)) is None:
        sessions = hass.data[DATA_SIGNALING_SESSIONS] = {}
        hass.http.register_view(CameraStreamSignalingView())

    token = secrets.token_urlsafe()
    sessions[token] = _SignalingSession(
        entity_id, _async_schedule_expiry(hass, token, SIGNALING_TIMEOUT)
    )
    return SIGNALING_URL.format(token=token)


@callback
def _async_schedule_expiry(
    hass: HomeAssistant, token: str, delay: float
) -> CALLBACK_TYPE:
    """Close the signaling session after a delay."""

    @callback
    def _expire(_now: object) -> None:
        _LOGGER.debug("Signaling session for %s expired", token)
        _async_close_session(hass, token)

    return async_call_later(hass, delay, _expire)


@callback
def _async_close_session(hass: HomeAssistant, token: str) -> None:
    """Close a signaling session and its camera WebRTC session."""
    if (session := hass.data[DATA_SIGNALING_SESSIONS].pop(token, None)) is None:
        return
    session.cancel_expiry()
    if session.session_id is not None:
        _async_close_camera_session(hass, session.entity_id, session.session_id)


def _embed_candidates(sdp: str, candidates: list[RTCIceCandidateInit]) -> str:
    """Add gathered ICE candidates to the media sections of an SDP answer."""
    lines = sdp.replace("\r\n", "\n").rstrip("\n").split("\n")
    media_starts = [idx for idx, line in enumerate(lines) if line.startswith("m=")]
    if not media_starts:
        return sdp

    mids: dict[str, int] = {}
    for section, start in enumerate(media_starts):
        end = media_starts[section + 1] if section + 1 < len(media_starts) else None
        for line in lines[start:end]:
            if line.startswith("a=mid:"):
                mids[line.removeprefix("a=mid:")] = section

    extra_lines: dict[int, list[str]] = {}
    for candidate in candidates:
        if candidate.sdp_mid is not None and candidate.sdp_mid in mids:
            section = mids[candidate.sdp_mid]
        elif (
            candidate.sdp_m_line_index is not None
            and candidate.sdp_m_line_index < len(media_starts)
        ):
            section = candidate.sdp_m_line_index
        else:
            _LOGGER.debug(
                "Adding candidate %s to the first media section", candidate.candidate
            )
            section = 0
        extra_lines.setdefault(section, []).append(f"a={candidate.candidate}")

    result: list[str] = lines[: media_starts[0]]
    for section, start in enumerate(media_starts):
        end = media_starts[section + 1] if section + 1 < len(media_starts) else None
        result.extend(
            line for line in lines[start:end] if line != "a=end-of-candidates"
        )
        result.extend(extra_lines.get(section, []))
        result.append("a=end-of-candidates")

    return "\r\n".join(result) + "\r\n"


async def _async_get_webrtc_answer(
    hass: HomeAssistant, camera_entity: camera.Camera, offer: str, session_id: str
) -> str:
    """Negotiate a WebRTC session and return an SDP answer with all candidates.

    The camera session is closed and HomeAssistantError raised on failure.
    """
    answer_future: asyncio.Future[str] = hass.loop.create_future()
    gathering_done = asyncio.Event()
    candidates: list[RTCIceCandidateInit] = []
    error: str | None = None

    @callback
    def send_message(message: camera.WebRTCMessage) -> None:
        """Collect the answer and candidates from the camera.

        Messages arriving after the answer is returned are ignored.
        """
        nonlocal error
        match message:
            case camera.WebRTCAnswer():
                if not answer_future.done():
                    answer_future.set_result(message.answer)
            case camera.WebRTCCandidate(candidate=RTCIceCandidateInit() as candidate):
                if candidate.candidate:
                    candidates.append(candidate)
                else:
                    gathering_done.set()
            case camera.WebRTCCandidate(candidate=candidate):
                candidates.append(RTCIceCandidateInit(candidate.candidate))
            case camera.WebRTCError():
                error = message.message
                gathering_done.set()
                if not answer_future.done():
                    answer_future.set_exception(HomeAssistantError(message.message))

    deadline = hass.loop.time() + RTC_ANSWER_TIMEOUT
    try:
        async with asyncio.timeout_at(deadline):
            await camera_entity.async_handle_async_webrtc_offer(
                offer, session_id, send_message
            )
            answer = await answer_future
    except TimeoutError as err:
        camera_entity.close_webrtc_session(session_id)
        raise HomeAssistantError(
            "Failed to negotiate WebRTC session: camera did not answer in time"
        ) from err
    except HomeAssistantError as err:
        camera_entity.close_webrtc_session(session_id)
        raise HomeAssistantError(f"Failed to negotiate WebRTC session: {err}") from err

    try:
        async with asyncio.timeout_at(
            min(deadline, hass.loop.time() + RTC_CANDIDATE_GATHERING_TIMEOUT)
        ):
            await gathering_done.wait()
    except TimeoutError:
        _LOGGER.debug(
            "ICE candidate gathering for WebRTC session %s did not complete in time",
            session_id,
        )

    if error is not None:
        camera_entity.close_webrtc_session(session_id)
        raise HomeAssistantError(f"Failed to negotiate WebRTC session: {error}")

    answer = _embed_candidates(answer, candidates)
    answer_candidates = [
        line.removeprefix("a=")
        for line in answer.split("\r\n")
        if line.startswith("a=candidate:")
    ]
    if not answer_candidates:
        camera_entity.close_webrtc_session(session_id)
        raise HomeAssistantError(
            "Failed to negotiate WebRTC session: no ICE candidates available"
        )
    _LOGGER.debug(
        "WebRTC answer for session %s includes ICE candidates: %s",
        session_id,
        answer_candidates,
    )
    return answer


@callback
def _async_close_camera_session(
    hass: HomeAssistant, entity_id: str, session_id: str
) -> None:
    """Close a camera WebRTC session, also when the camera is off."""
    if (component := hass.data.get(DATA_INSTANCES, {}).get(camera.DOMAIN)) is None:
        return
    if isinstance(camera_entity := component.get_entity(entity_id), camera.Camera):
        camera_entity.close_webrtc_session(session_id)


class CameraStreamSignalingView(HomeAssistantView):
    """Exchange the WebRTC offer and answer with a Google device.

    The token in the URL authenticates the request, like the HLS stream URLs.
    """

    url = SIGNALING_URL
    name = "api:google_assistant:camera_stream"
    requires_auth = False
    # Cast receivers send the request from https://www.gstatic.com
    cors_allowed = True

    async def post(self, request: web.Request, token: str) -> web.Response:
        """Handle a signaling message."""
        hass = request.app[KEY_HASS]
        if (session := hass.data[DATA_SIGNALING_SESSIONS].get(token)) is None:
            return self.json_message("Unknown session", HTTPStatus.NOT_FOUND)

        try:
            data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON", HTTPStatus.BAD_REQUEST)

        match data:
            case {"action": "offer", "sdp": str() as offer}:
                return await self._async_handle_offer(hass, token, session, offer)
            case {"action": "end"}:
                _LOGGER.debug("Google ended the stream of %s", session.entity_id)
                _async_close_session(hass, token)
                return self.json({})

        return self.json_message("Unsupported message", HTTPStatus.BAD_REQUEST)

    async def _async_handle_offer(
        self,
        hass: HomeAssistant,
        token: str,
        session: _SignalingSession,
        offer: str,
    ) -> web.Response:
        """Negotiate the camera WebRTC session and return the answer."""
        if session.session_id is not None:
            return self.json_message("Session already started", HTTPStatus.BAD_REQUEST)

        try:
            camera_entity = camera.get_camera_from_entity_id(hass, session.entity_id)
        except HomeAssistantError as err:
            _async_close_session(hass, token)
            return self.json_message(str(err), HTTPStatus.NOT_FOUND)

        session.session_id = session_id = secure_ulid_now()
        session.cancel_expiry()
        session.cancel_expiry = _async_schedule_expiry(
            hass, token, RTC_MAX_SESSION_DURATION
        )
        _LOGGER.debug(
            "Starting WebRTC session %s for %s", session_id, session.entity_id
        )

        try:
            answer = await _async_get_webrtc_answer(
                hass, camera_entity, offer, session_id
            )
        except HomeAssistantError as err:
            _LOGGER.debug("WebRTC session %s failed: %s", session_id, err)
            # The camera session is already closed
            session.session_id = None
            _async_close_session(hass, token)
            return self.json_message(str(err), HTTPStatus.INTERNAL_SERVER_ERROR)
        except BaseException:
            # E.g. Google closed the request, which cancels the handler
            if hass.data[DATA_SIGNALING_SESSIONS].get(token) is session:
                _async_close_session(hass, token)
            else:
                # Ended during negotiation, before the provider may have
                # registered the session to close
                _async_close_camera_session(hass, session.entity_id, session_id)
            raise

        if hass.data[DATA_SIGNALING_SESSIONS].get(token) is not session:
            # Ended or expired during negotiation, before the provider may
            # have registered the session to close
            _async_close_camera_session(hass, session.entity_id, session_id)
            return self.json_message("Session ended", HTTPStatus.NOT_FOUND)

        return self.json({"action": "answer", "sdp": answer})
