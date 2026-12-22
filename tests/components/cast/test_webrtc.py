"""Tests for streaming a camera to the Cast receiver over WebRTC."""

import asyncio
from collections.abc import Callable
from functools import partial
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from pychromecast.error import PyChromecastError
import pytest
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    Camera,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCClientConfiguration,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.components.cast.webrtc import WEBRTC_NAMESPACE, CastWebRTCController
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError


def _camera() -> MagicMock:
    """Return a camera that answers offers."""
    camera = MagicMock(spec=Camera)
    camera.async_get_webrtc_client_configuration.return_value = (
        WebRTCClientConfiguration(data_channel="channel")
    )

    async def handle_offer(
        offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        send_message(WebRTCAnswer("answer-sdp"))
        send_message(WebRTCCandidate(RTCIceCandidateInit("camera-candidate")))

    camera.async_handle_async_webrtc_offer = AsyncMock(side_effect=handle_offer)
    camera.async_on_webrtc_candidate = AsyncMock()
    return camera


def _sent(send: MagicMock) -> list[dict[str, Any]]:
    """Return the messages sent to the receiver."""
    assert all(call.args[0] == WEBRTC_NAMESPACE for call in send.call_args_list)
    return [call.args[1] for call in send.call_args_list]


async def _start(
    hass: HomeAssistant, camera: MagicMock, on_update: MagicMock | None = None
) -> tuple[CastWebRTCController, MagicMock, str]:
    """Start a stream, return its controller, the send function and session id."""
    controller = CastWebRTCController(hass, camera, on_update or MagicMock())
    socket_client = MagicMock()
    controller.registered(socket_client)
    controller.async_start()
    await hass.async_block_till_done()
    send = socket_client.send_app_message
    return controller, send, _sent(send)[0]["session_id"]


def _socket_client(*namespaces: str) -> MagicMock:
    """Return a socket client of a receiver running an app with `namespaces`."""
    socket_client = MagicMock()
    socket_client.app_namespaces = list(namespaces)
    return socket_client


def _receive(controller: CastWebRTCController, session_id: str, **message: Any) -> bool:
    return controller.receive_message(
        MagicMock(), {"session_id": session_id, **message}
    )


async def test_signalling(hass: HomeAssistant) -> None:
    """Test the receiver and the camera are connected in the right order."""
    camera = _camera()
    controller, send, session_id = await _start(hass, camera)

    # The receiver is told how to build its peer connection.
    start = _sent(send)[0]
    assert start["type"] == "start"
    assert start["dataChannel"] == "channel"
    assert "configuration" in start

    # The receiver's offer reaches the camera, the answer and candidate follow.
    assert _receive(controller, session_id, type="offer", sdp="offer-sdp")
    await hass.async_block_till_done()
    sent = _sent(send)[1:]
    assert [msg["type"] for msg in sent] == ["answer", "candidate"]
    assert all(msg["session_id"] == session_id for msg in sent)
    assert sent[0]["answer"] == "answer-sdp"
    assert sent[1]["candidate"]["candidate"] == "camera-candidate"
    camera.async_handle_async_webrtc_offer.assert_awaited_once()
    assert camera.async_handle_async_webrtc_offer.call_args.args[:2] == (
        "offer-sdp",
        session_id,
    )

    # A candidate from the receiver reaches the camera.
    assert _receive(
        controller,
        session_id,
        type="candidate",
        candidate={"candidate": "receiver-candidate", "sdpMLineIndex": 0},
    )
    await hass.async_block_till_done()
    camera.async_on_webrtc_candidate.assert_awaited_once_with(
        session_id, RTCIceCandidateInit("receiver-candidate", sdp_m_line_index=0)
    )

    # The first frame ends the wait, and the camera session ends with the app.
    assert _receive(controller, session_id, type="playing")
    await controller.async_wait_playing()
    controller.channel_disconnected()
    await hass.async_block_till_done()
    camera.close_webrtc_session.assert_called_once_with(session_id)


async def test_channel_connected_starts_stream_once(hass: HomeAssistant) -> None:
    """Test the stream starts when the receiver is up, however often it reports."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = _socket_client()
    controller.registered(socket_client)

    controller.channel_connected()
    controller.channel_connected()
    await hass.async_block_till_done()

    assert [msg["type"] for msg in _sent(socket_client.send_app_message)] == ["start"]


async def _launch(
    hass: HomeAssistant, camera: MagicMock
) -> tuple[CastWebRTCController, MagicMock, Callable[[bool, dict | None], None]]:
    """Start a stream on a receiver that isn't running, return the launch callback."""
    controller = CastWebRTCController(hass, camera, MagicMock())
    socket_client = _socket_client()
    controller.registered(socket_client)

    await hass.async_add_executor_job(controller.start)
    await hass.async_block_till_done()

    launch_app = socket_client.receiver_controller.launch_app
    launch_app.assert_called_once()
    assert launch_app.call_args.args == ("B45F4572",)
    return controller, socket_client, launch_app.call_args.kwargs["callback_function"]


async def test_start_launches_the_receiver(hass: HomeAssistant) -> None:
    """Test the receiver is launched, and starts the stream once it is up."""
    _, socket_client, _ = await _launch(hass, _camera())

    socket_client.send_app_message.assert_not_called()


async def test_start_with_the_receiver_running(hass: HomeAssistant) -> None:
    """Test a receiver that already runs the app starts the stream at once."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = _socket_client(WEBRTC_NAMESPACE)
    controller.registered(socket_client)

    await hass.async_add_executor_job(controller.start)
    await hass.async_block_till_done()

    socket_client.receiver_controller.launch_app.assert_not_called()
    assert [msg["type"] for msg in _sent(socket_client.send_app_message)] == ["start"]


async def test_start_after_close(hass: HomeAssistant) -> None:
    """Test a stream that ended doesn't start."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = _socket_client()
    controller.registered(socket_client)
    controller.channel_disconnected()
    await hass.async_block_till_done()

    controller.async_start()
    await hass.async_block_till_done()

    socket_client.send_app_message.assert_not_called()


async def test_start_after_unregistered(hass: HomeAssistant) -> None:
    """Test a start that runs late doesn't take the device back."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = _socket_client()
    controller.registered(socket_client)
    controller.unregistered()

    await hass.async_add_executor_job(controller.start)

    socket_client.receiver_controller.launch_app.assert_not_called()


async def test_streaming(hass: HomeAssistant) -> None:
    """Test the controller reports when the camera is shown and when it ends."""
    on_update = MagicMock()
    controller, _, session_id = await _start(hass, _camera(), on_update)
    assert not controller.is_streaming

    _receive(controller, session_id, type="playing")
    await hass.async_block_till_done()
    assert controller.is_streaming
    on_update.assert_called_once_with()

    controller.channel_disconnected()
    await hass.async_block_till_done()
    assert not controller.is_streaming
    assert on_update.call_count == 2


async def test_pause_and_play(hass: HomeAssistant) -> None:
    """Test the receiver is told to pause and to show the live picture again."""
    on_update = MagicMock()
    controller, send, session_id = await _start(hass, _camera(), on_update)
    _receive(controller, session_id, type="playing")
    await hass.async_block_till_done()
    on_update.reset_mock()

    await hass.async_add_executor_job(controller.set_paused, True)
    await hass.async_block_till_done()
    assert controller.is_paused
    assert _sent(send)[-1] == {"type": "pause", "session_id": session_id}

    await hass.async_add_executor_job(controller.set_paused, False)
    await hass.async_block_till_done()
    assert not controller.is_paused
    assert _sent(send)[-1] == {"type": "play", "session_id": session_id}
    assert on_update.call_count == 2

    await hass.async_add_executor_job(controller.set_paused, True)
    controller.channel_disconnected()
    await hass.async_block_till_done()
    assert not controller.is_paused


async def test_playing_after_close(hass: HomeAssistant) -> None:
    """Test a first frame that arrives after the stream ended is ignored."""
    on_update = MagicMock()
    controller, _, session_id = await _start(hass, _camera(), on_update)
    controller.channel_disconnected()
    await hass.async_block_till_done()
    on_update.reset_mock()

    _receive(controller, session_id, type="playing")
    await hass.async_block_till_done()

    assert not controller.is_streaming
    on_update.assert_not_called()


async def test_messages_keep_their_order(hass: HomeAssistant) -> None:
    """Test the answer is sent before the candidates that follow it."""
    controller, send, session_id = await _start(hass, _camera())
    candidate_sent = threading.Event()
    finished: list[str] = []

    def slow_answer(_namespace: str, data: dict[str, Any], **_kwargs: Any) -> None:
        if data["type"] == "answer":
            # Without the send lock the candidate is sent while this waits.
            candidate_sent.wait(0.05)
        else:
            candidate_sent.set()
        finished.append(data["type"])

    send.side_effect = slow_answer

    _receive(controller, session_id, type="offer", sdp="offer-sdp")
    await hass.async_block_till_done()

    assert finished == ["answer", "candidate"]


async def test_other_session_ignored(hass: HomeAssistant) -> None:
    """Test messages of another stream are dropped."""
    camera = _camera()
    controller, _, _ = await _start(hass, camera)

    assert _receive(controller, "other", type="offer", sdp="offer-sdp")
    await hass.async_block_till_done()

    camera.async_handle_async_webrtc_offer.assert_not_called()


async def test_unknown_message(hass: HomeAssistant) -> None:
    """Test other messages are left for other handlers."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())

    assert not controller.receive_message(MagicMock(), {"type": "unknown"})


@pytest.mark.parametrize(
    ("reason", "device_failed"),
    [("ice_connection_failed", True), ("media_loaded", False)],
)
async def test_receiver_failed(
    hass: HomeAssistant, reason: str, device_failed: bool
) -> None:
    """Test the receiver giving up before the first frame."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)

    _receive(controller, session_id, type="failed", reason=reason)

    with pytest.raises(HomeAssistantError) as err:
        await controller.async_wait_playing()
    assert err.value.translation_key == "webrtc_failed"
    assert controller.device_failed is device_failed
    camera.close_webrtc_session.assert_called_once_with(session_id)


async def test_receiver_closed_is_not_a_device_failure(hass: HomeAssistant) -> None:
    """Test the receiver closing before the first frame is not blamed on the device."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)

    controller.channel_disconnected()
    controller.channel_disconnected()

    with pytest.raises(HomeAssistantError):
        await controller.async_wait_playing()
    assert not controller.device_failed
    await hass.async_block_till_done()
    camera.close_webrtc_session.assert_called_once_with(session_id)


async def test_launch_failed(hass: HomeAssistant) -> None:
    """Test a receiver that can't be launched fails the stream at once."""
    controller, _, launched = await _launch(hass, _camera())

    await hass.async_add_executor_job(launched, False, None)

    with pytest.raises(HomeAssistantError) as err:
        await controller.async_wait_playing()
    assert err.value.translation_key == "webrtc_failed"
    assert controller.device_failed


async def test_launch_succeeded(hass: HomeAssistant) -> None:
    """Test a launched receiver is left to start the stream."""
    camera = _camera()
    controller, _, launched = await _launch(hass, camera)

    await hass.async_add_executor_job(launched, True, None)
    await hass.async_block_till_done()

    camera.close_webrtc_session.assert_not_called()
    assert not controller.device_failed


async def test_receiver_failed_while_playing(hass: HomeAssistant) -> None:
    """Test the camera session ends when the receiver loses a playing stream."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)
    _receive(controller, session_id, type="playing")

    _receive(controller, session_id, type="failed", reason="ice")
    await hass.async_block_till_done()

    await controller.async_wait_playing()
    camera.close_webrtc_session.assert_called_once_with(session_id)


async def test_pychromecast_thread(hass: HomeAssistant) -> None:
    """Test the handlers that pychromecast calls on its own thread."""
    camera = _camera()
    on_update = MagicMock(side_effect=lambda: hass.verify_event_loop_thread("update"))
    camera.close_webrtc_session.side_effect = lambda _: hass.verify_event_loop_thread(
        "close"
    )
    controller = CastWebRTCController(hass, camera, on_update)
    socket_client = MagicMock()
    controller.registered(socket_client)

    await hass.async_add_executor_job(controller.channel_connected)
    await hass.async_block_till_done()
    send = socket_client.send_app_message
    session_id = _sent(send)[0]["session_id"]

    await hass.async_add_executor_job(
        partial(_receive, controller, session_id, type="offer", sdp="offer-sdp")
    )
    await hass.async_block_till_done()
    assert [msg["type"] for msg in _sent(send)] == ["start", "answer", "candidate"]

    await hass.async_add_executor_job(
        partial(_receive, controller, session_id, type="playing")
    )
    await controller.async_wait_playing()
    assert controller.is_streaming

    await hass.async_add_executor_job(controller.channel_disconnected)
    await hass.async_block_till_done()
    assert not controller.is_streaming
    camera.close_webrtc_session.assert_called_once_with(session_id)
    on_update.assert_called()


async def test_unregistered(hass: HomeAssistant) -> None:
    """Test a replaced stream ends the camera session, and is not a failure."""
    camera = _camera()
    on_update = MagicMock()
    camera.close_webrtc_session.side_effect = lambda _: hass.verify_event_loop_thread(
        "close"
    )
    controller, _, session_id = await _start(hass, camera, on_update)

    await hass.async_add_executor_job(controller.unregistered)
    await hass.async_block_till_done()

    camera.close_webrtc_session.assert_called_once_with(session_id)
    on_update.assert_not_called()
    await controller.async_wait_playing()


async def test_send_after_unregistered(hass: HomeAssistant) -> None:
    """Test a message that races with unregistering is dropped."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = MagicMock()
    controller.registered(socket_client)

    # pychromecast unregisters on its thread before the loop learns about it.
    controller.unregistered()
    controller.async_start()
    await hass.async_block_till_done()

    socket_client.send_app_message.assert_not_called()


async def test_send_error(hass: HomeAssistant) -> None:
    """Test a device that can't be reached fails the stream."""
    controller = CastWebRTCController(hass, _camera(), MagicMock())
    socket_client = MagicMock()
    socket_client.send_app_message.side_effect = PyChromecastError
    controller.registered(socket_client)

    controller.async_start()

    with pytest.raises(HomeAssistantError) as err:
        await controller.async_wait_playing()
    assert err.value.translation_key == "webrtc_failed"


async def _offer_with_error(
    offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
) -> None:
    send_message(WebRTCError("code", "camera went away"))


@pytest.mark.parametrize(
    "handle_offer",
    [HomeAssistantError("no"), _offer_with_error],
    ids=["raises", "reports"],
)
async def test_camera_error(
    hass: HomeAssistant, handle_offer: HomeAssistantError | Callable[..., Any]
) -> None:
    """Test a camera that refuses the offer."""
    camera = _camera()
    camera.async_handle_async_webrtc_offer.side_effect = handle_offer
    controller, send, session_id = await _start(hass, camera)

    _receive(controller, session_id, type="offer", sdp="offer-sdp")
    await hass.async_block_till_done()

    assert _sent(send)[-1]["type"] == "error"
    with pytest.raises(HomeAssistantError) as err:
        await controller.async_wait_playing()
    assert err.value.translation_key == "webrtc_failed"
    assert not controller.device_failed


async def test_camera_message_after_close(hass: HomeAssistant) -> None:
    """Test an answer the camera sends after the stream ended is dropped."""
    camera = _camera()
    release = asyncio.Event()

    async def late_answer(
        offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        await release.wait()
        send_message(WebRTCAnswer("answer-sdp"))

    camera.async_handle_async_webrtc_offer.side_effect = late_answer
    controller, send, session_id = await _start(hass, camera)
    _receive(controller, session_id, type="offer", sdp="offer-sdp")
    await asyncio.sleep(0)
    controller.channel_disconnected()
    await asyncio.sleep(0)

    release.set()
    await hass.async_block_till_done()

    assert [msg["type"] for msg in _sent(send)] == ["start"]


async def test_offer_without_sdp(hass: HomeAssistant) -> None:
    """Test an offer that has no SDP."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)

    _receive(controller, session_id, type="offer")

    with pytest.raises(HomeAssistantError):
        await controller.async_wait_playing()
    camera.async_handle_async_webrtc_offer.assert_not_called()


async def test_offer_after_close(hass: HomeAssistant) -> None:
    """Test an offer that arrives after the stream ended opens no session."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)
    controller.channel_disconnected()
    await hass.async_block_till_done()

    _receive(controller, session_id, type="offer", sdp="offer-sdp")
    await hass.async_block_till_done()

    camera.async_handle_async_webrtc_offer.assert_not_called()


@pytest.mark.parametrize(
    "candidate", [None, {}, {"candidate": "c", "sdpMLineIndex": "x"}]
)
async def test_invalid_candidate(hass: HomeAssistant, candidate: Any) -> None:
    """Test a candidate that can't be read is ignored."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)

    _receive(controller, session_id, type="candidate", candidate=candidate)
    await hass.async_block_till_done()

    camera.async_on_webrtc_candidate.assert_not_called()


async def test_candidate_rejected(hass: HomeAssistant) -> None:
    """Test a camera that refuses a candidate doesn't end the stream."""
    camera = _camera()
    camera.async_on_webrtc_candidate.side_effect = HomeAssistantError("no")
    controller, _, session_id = await _start(hass, camera)

    _receive(controller, session_id, type="candidate", candidate={"candidate": "c"})
    await hass.async_block_till_done()
    _receive(controller, session_id, type="playing")

    await controller.async_wait_playing()


async def test_timeout_while_sending_camera_error(hass: HomeAssistant) -> None:
    """Test a slow send of a camera error doesn't count against the device."""
    camera = _camera()
    camera.async_handle_async_webrtc_offer.side_effect = _offer_with_error
    controller, send, session_id = await _start(hass, camera)
    sending, release = threading.Event(), threading.Event()

    def slow_send(*_args: Any, **_kwargs: Any) -> None:
        sending.set()
        release.wait(5)

    send.side_effect = slow_send
    _receive(controller, session_id, type="offer", sdp="offer-sdp")
    assert await hass.async_add_executor_job(sending.wait, 5)

    with (
        patch("homeassistant.components.cast.webrtc.START_TIMEOUT", 0),
        pytest.raises(HomeAssistantError),
    ):
        await controller.async_wait_playing()
    release.set()

    assert not controller.device_failed


async def test_timeout(hass: HomeAssistant) -> None:
    """Test a receiver that never shows a frame."""
    camera = _camera()
    controller, _, session_id = await _start(hass, camera)

    with (
        patch("homeassistant.components.cast.webrtc.START_TIMEOUT", 0),
        pytest.raises(HomeAssistantError) as err,
    ):
        await controller.async_wait_playing()

    assert err.value.translation_key == "webrtc_timeout"
    assert controller.device_failed
    camera.close_webrtc_session.assert_called_once_with(session_id)
