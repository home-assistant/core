"""Tests for leasing native camera restreams."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, Mock, call, patch
from urllib.parse import urlsplit, urlunsplit

from aiohttp import (
    ClientConnectionError,
    ClientSession,
    WSServerHandshakeError,
    encode_basic_auth,
    web,
)
import pytest

from homeassistant.components.go2rtc.native_restream import (
    NativeWebRTCRestream,
    RestreamError,
    Signal,
    bundle_mline_index,
    h264_only_offer,
)

OFFER = (
    "v=0\r\n"
    "a=group:BUNDLE video audio\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
    "a=mid:audio\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 96 97 100\r\n"
    "a=rtpmap:96 H264/90000\r\n"
    "a=fmtp:96 packetization-mode=1;profile-level-id=42001f\r\n"
    "a=rtpmap:97 H264/90000\r\n"
    "a=fmtp:97 packetization-mode=1;profile-level-id=640032\r\n"
    "a=rtpmap:100 H265/90000\r\n"
    "a=fmtp:100 profile-id=1\r\n"
    "a=rtcp-fb:100 nack pli\r\n"
    "a=rtcp-fb:97 nack pli\r\n"
    "a=rtcp-fb:* transport-cc\r\n"
    "a=mid:video\r\n"
    "a=ice-ufrag:fake\r\n"
)

pytestmark = pytest.mark.usefixtures("socket_enabled")


@dataclass
class RestreamHarness:
    """A go2rtc API and native camera mock on localhost."""

    client: ClientSession
    api_url: str = ""
    registered: dict[str, str] = field(default_factory=dict)
    reject_put: bool = False
    reject_delete: bool = False
    delete_failures: int = 0
    delete_attempts: int = 0
    leases: list[NativeWebRTCRestream] = field(default_factory=list)
    offer: AsyncMock = field(default_factory=AsyncMock)
    candidate: AsyncMock = field(default_factory=AsyncMock)
    close_session: Mock = field(default_factory=Mock)

    async def put(self, request: web.Request) -> web.Response:
        """Accept a stream registration."""
        if self.reject_put:
            return web.Response(status=400)
        self.registered[request.query["name"]] = request.query["src"]
        return web.Response()

    async def delete(self, request: web.Request) -> web.Response:
        """Remove a registered stream."""
        self.delete_attempts += 1
        if self.delete_failures:
            self.delete_failures -= 1
            return web.Response(status=500)
        if self.reject_delete:
            return web.Response(status=500)
        self.registered.pop(request.query["src"], None)
        return web.Response()

    async def new_lease(self) -> tuple[NativeWebRTCRestream, str, dict[str, str]]:
        """Register a stream and return its signaling URL and authorization."""
        lease = NativeWebRTCRestream(
            api_session=self.client,
            api_url=self.api_url,
            rtsp_port=18554,
            offer=self.offer,
            candidate=self.candidate,
            close_session=self.close_session,
        )
        self.leases.append(lease)
        await lease.start()
        source = self.registered[urlsplit(lease.rtsp_url).path[1:]]
        parsed = urlsplit(source.removeprefix("webrtc:"))
        assert parsed.username is not None
        assert parsed.password is not None
        auth = {"Authorization": encode_basic_auth(parsed.username, parsed.password)}
        uri = urlunsplit(
            (parsed.scheme, f"{parsed.hostname}:{parsed.port}", parsed.path, "", "")
        )
        return lease, uri, auth


@pytest.fixture
async def restream() -> AsyncGenerator[RestreamHarness]:
    """Set up a mock go2rtc HTTP API and native camera callbacks."""
    async with ClientSession() as client:
        harness = RestreamHarness(client)

        async def answer(_sdp: str, _session_id: str, emit: Signal) -> None:
            """Emit a candidate before the answer to exercise ordering."""
            emit("candidate", "candidate:remote")
            emit("answer", "fake-answer")

        harness.offer.side_effect = answer
        app = web.Application()
        app.router.add_put("/api/streams", harness.put)
        app.router.add_delete("/api/streams", harness.delete)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        harness.api_url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            yield harness
        finally:
            for lease in harness.leases:
                await lease.close()
            await runner.cleanup()


async def test_source_registration_is_lazy(restream: RestreamHarness) -> None:
    """Registration does not open a camera until a viewer connects."""
    lease, _, _ = await restream.new_lease()
    assert lease.rtsp_url.startswith("rtsp://127.0.0.1:18554/")
    restream.offer.assert_not_awaited()
    assert len(restream.registered) == 1
    await lease.close()
    assert not restream.registered
    restream.close_session.assert_not_called()


async def test_signal_order_and_lifetime(restream: RestreamHarness) -> None:
    """Keep the native session alive after signaling until the lease closes."""
    lease, uri, auth = await restream.new_lease()
    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/candidate", "value": "candidate:early"})
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        assert await ws.receive_json() == {
            "type": "webrtc/answer",
            "value": "fake-answer",
        }
        assert await ws.receive_json() == {
            "type": "webrtc/candidate",
            "value": "candidate:remote",
        }
        await ws.send_json({"type": "webrtc/candidate", "value": "candidate:late"})
    await asyncio.sleep(0)
    assert restream.offer.await_args_list[-1].args[0] == h264_only_offer(OFFER)
    session_id = restream.offer.await_args_list[-1].args[1]
    assert restream.candidate.await_args_list[0].args == (
        session_id,
        "candidate:early",
        1,
    )
    assert restream.candidate.await_args_list[1].args == (
        session_id,
        "candidate:late",
        1,
    )
    restream.close_session.assert_not_called()
    await lease.close()
    await lease.close()
    restream.close_session.assert_called_once_with(session_id)
    assert not restream.registered


async def test_signaling_can_idle_after_answer(restream: RestreamHarness) -> None:
    """The handshake deadline must not apply to subsequent ICE messages."""
    candidate_received = asyncio.Event()
    restream.candidate.side_effect = lambda *args: candidate_received.set()
    lease, uri, auth = await restream.new_lease()
    with patch(
        "homeassistant.components.go2rtc.native_restream._HANDSHAKE_TIMEOUT", 0.25
    ):
        async with restream.client.ws_connect(uri, headers=auth) as ws:
            await ws.send_json({"type": "webrtc/offer", "value": OFFER})
            assert (await ws.receive_json())["type"] == "webrtc/answer"
            await ws.receive_json()
            await asyncio.sleep(0.5)
            await ws.send_json({"type": "webrtc/candidate", "value": "candidate:late"})
            await asyncio.wait_for(candidate_received.wait(), timeout=5)
    restream.close_session.assert_not_called()
    await lease.close()


async def test_signaling_times_out_without_answer(restream: RestreamHarness) -> None:
    """An unanswered offer still closes the native session."""
    restream.offer.side_effect = None
    lease, uri, auth = await restream.new_lease()
    with patch(
        "homeassistant.components.go2rtc.native_restream._HANDSHAKE_TIMEOUT", 0.25
    ):
        async with restream.client.ws_connect(uri, headers=auth) as ws:
            await ws.send_json({"type": "webrtc/offer", "value": OFFER})
            assert (await ws.receive(timeout=5)).type.name != "TEXT"
    await asyncio.sleep(0)
    restream.close_session.assert_called_once_with(
        restream.offer.await_args_list[-1].args[1]
    )
    await lease.close()


async def test_reconnect_replaces_native_session(restream: RestreamHarness) -> None:
    """Retire the old native session when go2rtc reconnects to the lease."""
    lease, uri, auth = await restream.new_lease()
    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        assert (await ws.receive_json())["type"] == "webrtc/answer"
        await ws.receive_json()
    await asyncio.sleep(0)
    first_id = restream.offer.await_args_list[-1].args[1]
    restream.close_session.assert_not_called()

    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        assert (await ws.receive_json())["type"] == "webrtc/answer"
        await ws.receive_json()
        second_id = restream.offer.await_args_list[-1].args[1]
        assert second_id != first_id
        restream.close_session.assert_called_once_with(first_id)
    await lease.close()
    assert restream.close_session.call_args_list == [call(first_id), call(second_id)]


async def test_failed_error_write_closes_native_session(
    restream: RestreamHarness,
) -> None:
    """Do not retain a failed native session if sending its error fails."""
    lease, uri, auth = await restream.new_lease()
    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        assert (await ws.receive_json())["type"] == "webrtc/answer"
        await ws.receive_json()
        with patch.object(web.WebSocketResponse, "send_json", side_effect=OSError):
            restream.offer.await_args_list[-1].args[2](
                "error", "Camera signaling failed"
            )
            await ws.receive()
    await asyncio.sleep(0)
    restream.close_session.assert_called_once_with(
        restream.offer.await_args_list[-1].args[1]
    )
    await lease.close()
    restream.close_session.assert_called_once()


async def test_signaling_tcp_disconnect_after_answer(restream: RestreamHarness) -> None:
    """Retain the native camera when go2rtc disconnects without a WS close."""
    lease, uri, auth = await restream.new_lease()
    async with ClientSession() as session:
        ws = await session.ws_connect(uri, headers=auth)
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        assert (await ws.receive_json())["type"] == "webrtc/answer"
        await ws.receive_json()
        # Closing the HTTP client drops the underlying connection.
        await session.close()
    await asyncio.sleep(0)
    restream.close_session.assert_not_called()
    await lease.close()
    restream.close_session.assert_called_once()


@pytest.mark.parametrize("origin", [None, "http://example.test"])
async def test_unauthorized_connections(
    restream: RestreamHarness, origin: str | None
) -> None:
    """Reject unauthenticated or cross-origin connections."""
    lease, uri, auth = await restream.new_lease()
    with pytest.raises(WSServerHandshakeError) as error:
        await restream.client.ws_connect(
            uri, headers=auth if origin else None, origin=origin
        )
    assert error.value.status == 401
    restream.offer.assert_not_awaited()
    await lease.close()


@pytest.mark.parametrize(
    "offer",
    [
        pytest.param("not-an-offer", id="invalid"),
        pytest.param(OFFER.replace("H264/90000", "H265/90000"), id="hevc-only"),
    ],
)
async def test_bad_offer_does_not_start_camera(
    restream: RestreamHarness, offer: str
) -> None:
    """Reject an invalid or unsupported offer before opening the camera."""
    lease, uri, auth = await restream.new_lease()
    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/offer", "value": offer})
        assert (await ws.receive()).type.name != "TEXT"
    restream.offer.assert_not_awaited()
    restream.close_session.assert_not_called()
    await lease.close()


async def test_offer_failure_closes_partial_session(restream: RestreamHarness) -> None:
    """Close a native session if its offer fails partway through setup."""
    restream.offer.side_effect = RestreamError("simulated failure")
    lease, uri, auth = await restream.new_lease()
    async with restream.client.ws_connect(uri, headers=auth) as ws:
        await ws.send_json({"type": "webrtc/offer", "value": OFFER})
        await ws.receive()
    await lease.close()
    restream.close_session.assert_called_once_with(
        restream.offer.await_args_list[-1].args[1]
    )
    assert not restream.registered


async def test_cancelled_websocket_close_cleans_listener(
    restream: RestreamHarness,
) -> None:
    """Close the listener and unregister even if WebSocket close is cancelled."""
    lease, uri, auth = await restream.new_lease()
    with (
        patch.object(
            lease, "_ws", Mock(close=AsyncMock(side_effect=asyncio.CancelledError))
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await lease.close()

    assert not restream.registered
    with pytest.raises(ClientConnectionError):
        await restream.client.ws_connect(uri, headers=auth)


async def test_failed_registration_cleans_up(restream: RestreamHarness) -> None:
    """Clean up a rejected stream registration before opening the camera."""
    restream.reject_put = True
    with pytest.raises(RestreamError):
        await restream.new_lease()
    assert not restream.registered
    restream.offer.assert_not_awaited()


async def test_failed_delete_is_logged(
    restream: RestreamHarness, caplog: pytest.LogCaptureFixture
) -> None:
    """Report rejected removal without exposing the source credentials."""
    lease, _, _ = await restream.new_lease()
    restream.reject_delete = True
    await lease.close()
    assert "Unable to remove native restream" in caplog.text
    assert restream.delete_attempts == 3
    restream.close_session.assert_not_called()
    restream.reject_delete = False
    await lease.close()
    assert not restream.registered


async def test_transient_delete_failure(restream: RestreamHarness) -> None:
    """Retry transient go2rtc failures before releasing the lease."""
    lease, _, _ = await restream.new_lease()
    restream.delete_failures = 1
    await lease.close()
    assert restream.delete_attempts == 2
    assert not restream.registered
    await lease.close()
    assert restream.delete_attempts == 2


async def test_two_leases_are_distinct(restream: RestreamHarness) -> None:
    """Each viewer has a unique stream and capability."""
    first, _, auth1 = await restream.new_lease()
    second, uri2, auth2 = await restream.new_lease()
    assert first.rtsp_url != second.rtsp_url
    assert auth1 != auth2
    with pytest.raises(WSServerHandshakeError):
        await restream.client.ws_connect(uri2, headers=auth1)
    await first.close()
    assert len(restream.registered) == 1
    await second.close()
    assert not restream.registered


@pytest.mark.parametrize(
    ("offer", "index"), [(OFFER, 1), ("m=video 9 UDP/TLS/RTP/SAVPF 96\r\n", 0)]
)
def test_candidate_bundle_index(offer: str, index: int) -> None:
    """Map candidate strings to the bundled ICE transport."""
    assert bundle_mline_index(offer) == index


def test_missing_bundle_group() -> None:
    """Reject an offer whose media sections have separate ICE transports."""
    with pytest.raises(RestreamError):
        bundle_mline_index(OFFER.replace("a=group:BUNDLE video audio\r\n", ""))


def test_h264_only_offer() -> None:
    """Remove HEVC payload IDs without altering H.264 and ICE attributes."""
    expected = (
        OFFER.replace("SAVPF 96 97 100", "SAVPF 96 97")
        .replace("a=rtpmap:100 H265/90000\r\n", "")
        .replace("a=fmtp:100 profile-id=1\r\n", "")
        .replace("a=rtcp-fb:100 nack pli\r\n", "")
    )
    assert h264_only_offer(OFFER) == expected
    assert h264_only_offer(expected) == expected
    assert bundle_mline_index(expected) == 1
