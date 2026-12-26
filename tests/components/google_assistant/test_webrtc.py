"""Tests for the Google Assistant camera WebRTC signaling."""

from datetime import timedelta
from http import HTTPStatus
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator
from webrtc_models import RTCIceCandidate, RTCIceCandidateInit

from homeassistant.components.camera import (
    StreamType,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.components.google_assistant import webrtc
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import mock_camera_entity

ENTITY_ID = "camera.office"
OFFER = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:0\r\n"
ANSWER = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:0\r\n"
CANDIDATE = "candidate:1 1 udp 2130706431 192.168.1.10 5000 typ host"
CANDIDATE_IPV6 = "candidate:2 1 udp 2130706431 fe80::1 5000 typ host"
ANSWER_MESSAGES = [
    WebRTCAnswer(ANSWER),
    WebRTCCandidate(RTCIceCandidateInit(CANDIDATE, sdp_mid="0")),
    WebRTCCandidate(RTCIceCandidateInit("")),
]


def _answer_with_candidates(
    camera_entity: Mock, messages: list[WebRTCAnswer | WebRTCCandidate | WebRTCError]
) -> None:
    """Make the camera answer an offer with the given messages."""

    async def handle_offer(
        offer: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        for message in messages:
            send_message(message)

    camera_entity.async_handle_async_webrtc_offer.side_effect = handle_offer


async def _setup(hass: HomeAssistant) -> tuple[Mock, str]:
    """Set up a WebRTC camera and return it with its signaling path."""
    await async_setup_component(hass, "http", {})
    camera_entity = mock_camera_entity(hass, {StreamType.WEB_RTC})
    return camera_entity, webrtc.async_create_signaling_path(hass, ENTITY_ID)


async def test_offer(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test an offer is answered with all candidates, including IPv6."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(
        camera_entity,
        [
            WebRTCAnswer(ANSWER),
            WebRTCCandidate(RTCIceCandidateInit(CANDIDATE, sdp_mid="0")),
            WebRTCCandidate(RTCIceCandidateInit(CANDIDATE_IPV6, sdp_mid="0")),
            WebRTCCandidate(RTCIceCandidateInit("")),
        ],
    )
    client = await hass_client_no_auth()

    resp = await client.post(
        path, json={"action": "offer", "deviceId": ENTITY_ID, "sdp": OFFER}
    )

    assert resp.status == HTTPStatus.OK
    assert await resp.json() == {
        "action": "answer",
        "sdp": (
            f"{ANSWER}a={CANDIDATE}\r\na={CANDIDATE_IPV6}\r\na=end-of-candidates\r\n"
        ),
    }
    assert camera_entity.async_handle_async_webrtc_offer.call_args.args[0] == OFFER


TWO_SECTION_ANSWER = (
    "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:audio\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:video\r\na=end-of-candidates\r\n"
)


@pytest.mark.parametrize(
    ("answer", "messages", "expected"),
    [
        pytest.param(
            TWO_SECTION_ANSWER,
            [
                WebRTCCandidate(RTCIceCandidateInit(CANDIDATE, sdp_mid="video")),
                WebRTCCandidate(
                    RTCIceCandidateInit(CANDIDATE_IPV6, sdp_m_line_index=0)
                ),
                WebRTCCandidate(RTCIceCandidate("candidate:3")),
                WebRTCCandidate(RTCIceCandidateInit("candidate:4", sdp_mid="other")),
            ],
            (
                "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:audio\r\n"
                f"a={CANDIDATE_IPV6}\r\na=candidate:3\r\na=candidate:4\r\n"
                "a=end-of-candidates\r\n"
                "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:video\r\n"
                f"a={CANDIDATE}\r\na=end-of-candidates\r\n"
            ),
            id="media_sections",
        ),
    ],
)
async def test_offer_candidate_placement(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    answer: str,
    messages: list[WebRTCCandidate],
    expected: str,
) -> None:
    """Test candidates are added to their media section, or the first one.

    Without the end of candidates, the answer is returned after a timeout.
    """
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, [WebRTCAnswer(answer), *messages])
    client = await hass_client_no_auth()

    with patch.object(webrtc, "RTC_CANDIDATE_GATHERING_TIMEOUT", 0):
        resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.OK
    assert (await resp.json())["sdp"] == expected


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param(
            [WebRTCAnswer(ANSWER), WebRTCCandidate(RTCIceCandidateInit(""))],
            id="no_candidates",
        ),
        pytest.param(
            [
                WebRTCAnswer("v=0\r\n"),
                WebRTCCandidate(RTCIceCandidateInit(CANDIDATE)),
                WebRTCCandidate(RTCIceCandidateInit("")),
            ],
            id="no_media_sections",
        ),
    ],
)
async def test_offer_without_candidates(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    messages: list[WebRTCAnswer | WebRTCCandidate],
) -> None:
    """Test an answer without ICE candidates fails and closes the session."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, messages)
    client = await hass_client_no_auth()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert await resp.json() == {
        "message": "Failed to negotiate WebRTC session: no ICE candidates available"
    }
    camera_entity.close_webrtc_session.assert_called_once()


async def test_offer_unexpected_error(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test an unexpected error closes the session, like a cancelled request."""
    camera_entity, path = await _setup(hass)
    camera_entity.async_handle_async_webrtc_offer.side_effect = RuntimeError
    client = await hass_client_no_auth()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]
    camera_entity.close_webrtc_session.assert_called_once_with(session_id)
    resp = await client.post(path, json={"action": "end"})
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_offer_answer_timeout(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test the session is closed when the camera doesn't answer in time."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, [])
    client = await hass_client_no_auth()

    with patch.object(webrtc, "RTC_ANSWER_TIMEOUT", 0):
        resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert await resp.json() == {
        "message": "Failed to negotiate WebRTC session: camera did not answer in time"
    }
    camera_entity.close_webrtc_session.assert_called_once()


async def test_offer_error_after_answer(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test the session is closed when the camera fails while gathering."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(
        camera_entity,
        [WebRTCAnswer(ANSWER), WebRTCError("webrtc_offer_failed", "Stream lost")],
    )
    client = await hass_client_no_auth()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert await resp.json() == {
        "message": "Failed to negotiate WebRTC session: Stream lost"
    }
    camera_entity.close_webrtc_session.assert_called_once()


async def test_end_after_camera_renamed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test ending a stream closes the camera session after a rename."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, ANSWER_MESSAGES)
    client = await hass_client_no_auth()
    await client.post(path, json={"action": "offer", "sdp": OFFER})
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]
    # The camera is no longer found by its old entity ID
    hass.data[DATA_INSTANCES]["camera"].get_entity.return_value = None

    resp = await client.post(path, json={"action": "end"})

    assert resp.status == HTTPStatus.OK
    camera_entity.close_webrtc_session.assert_called_once_with(session_id)


async def test_cors_preflight(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a Cast receiver on gstatic.com can send signaling messages."""
    _, path = await _setup(hass)
    client = await hass_client_no_auth()

    resp = await client.options(
        path,
        headers={
            "Origin": "https://www.gstatic.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )

    assert resp.status == HTTPStatus.OK
    assert resp.headers["Access-Control-Allow-Origin"] == "https://www.gstatic.com"


async def test_end(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test ending the stream closes the camera session and the signaling URL."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, ANSWER_MESSAGES)
    client = await hass_client_no_auth()
    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]

    resp = await client.post(path, json={"action": "end", "deviceId": ENTITY_ID})

    assert resp.status == HTTPStatus.OK
    assert await resp.json() == {}
    camera_entity.close_webrtc_session.assert_called_once_with(session_id)
    resp = await client.post(path, json={"action": "end"})
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_unknown_token(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a signaling URL with an unknown token is rejected."""
    await _setup(hass)
    client = await hass_client_no_auth()

    resp = await client.post(
        webrtc.SIGNALING_URL.format(token="unknown"),
        json={"action": "offer", "sdp": OFFER},
    )

    assert resp.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("not json", id="invalid_json"),
        pytest.param('{"action": "answer", "sdp": "v=0"}', id="answer"),
        pytest.param('{"action": "offer"}', id="offer_without_sdp"),
        pytest.param('["offer"]', id="not_an_object"),
    ],
)
async def test_invalid_message(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, body: str
) -> None:
    """Test invalid signaling messages are rejected."""
    camera_entity, path = await _setup(hass)
    client = await hass_client_no_auth()

    resp = await client.post(path, data=body)

    assert resp.status == HTTPStatus.BAD_REQUEST
    camera_entity.async_handle_async_webrtc_offer.assert_not_called()


async def test_second_offer(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a signaling URL only starts one session."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, ANSWER_MESSAGES)
    client = await hass_client_no_auth()
    await client.post(path, json={"action": "offer", "sdp": OFFER})

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.BAD_REQUEST
    camera_entity.async_handle_async_webrtc_offer.assert_called_once()


async def test_offer_error(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a failed negotiation closes the signaling URL."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(
        camera_entity, [WebRTCError("webrtc_offer_failed", "Camera offline")]
    )
    client = await hass_client_no_auth()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert await resp.json() == {
        "message": "Failed to negotiate WebRTC session: Camera offline"
    }
    camera_entity.close_webrtc_session.assert_called_once()
    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_offer_camera_off(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test an offer for a camera that is off is rejected."""
    camera_entity, path = await _setup(hass)
    camera_entity.is_on = False
    client = await hass_client_no_auth()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.NOT_FOUND
    camera_entity.async_handle_async_webrtc_offer.assert_not_called()


async def test_end_during_negotiation(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a session ended during negotiation is closed once it has an answer."""
    camera_entity, path = await _setup(hass)
    client = await hass_client_no_auth()

    async def handle_offer(
        offer: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        await client.post(path, json={"action": "end"})
        for message in ANSWER_MESSAGES:
            send_message(message)

    camera_entity.async_handle_async_webrtc_offer.side_effect = handle_offer

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.NOT_FOUND
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]
    assert [
        call.args for call in camera_entity.close_webrtc_session.call_args_list
    ] == [
        (session_id,),
        (session_id,),
    ]


async def test_end_during_negotiation_then_error(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a session ended during negotiation is closed when negotiation fails."""
    camera_entity, path = await _setup(hass)
    client = await hass_client_no_auth()

    async def handle_offer(
        offer: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        await client.post(path, json={"action": "end"})
        raise RuntimeError

    camera_entity.async_handle_async_webrtc_offer.side_effect = handle_offer

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]
    assert [
        call.args for call in camera_entity.close_webrtc_session.call_args_list
    ] == [
        (session_id,),
        (session_id,),
    ]


async def test_signaling_timeout(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test the signaling URL expires when Google doesn't send an offer."""
    _, path = await _setup(hass)
    client = await hass_client_no_auth()

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=webrtc.SIGNALING_TIMEOUT)
    )
    await hass.async_block_till_done()

    resp = await client.post(path, json={"action": "offer", "sdp": OFFER})
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_max_session_duration(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test a session is closed after the maximum duration."""
    camera_entity, path = await _setup(hass)
    _answer_with_candidates(camera_entity, ANSWER_MESSAGES)
    client = await hass_client_no_auth()
    await client.post(path, json={"action": "offer", "sdp": OFFER})
    session_id = camera_entity.async_handle_async_webrtc_offer.call_args.args[1]
    start = dt_util.utcnow()

    async_fire_time_changed(hass, start + timedelta(seconds=webrtc.SIGNALING_TIMEOUT))
    await hass.async_block_till_done()
    camera_entity.close_webrtc_session.assert_not_called()

    async_fire_time_changed(
        hass, start + timedelta(seconds=webrtc.RTC_MAX_SESSION_DURATION)
    )
    await hass.async_block_till_done()
    camera_entity.close_webrtc_session.assert_called_once_with(session_id)
