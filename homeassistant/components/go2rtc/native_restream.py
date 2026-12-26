"""Lease a native WebRTC camera restream for an RTSP consumer."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from json import JSONDecodeError
import logging
import re
from secrets import compare_digest, token_hex
from typing import Self
from uuid import uuid4

from aiohttp import ClientError, ClientSession, WSMsgType, encode_basic_auth, web

_LOGGER = logging.getLogger(__name__)
_MAX_CANDIDATES = 128
_HANDSHAKE_TIMEOUT = 20
_API_TIMEOUT = 10
_REMOVE_ATTEMPTS = 3
_REMOVE_TIMEOUT = 3
_REMOVE_RETRY_DELAY = 0.25

Signal = Callable[[str, str], None]
Offer = Callable[[str, str, Signal], Awaitable[None]]
Candidate = Callable[[str, str, int], Awaitable[None]]
CloseSession = Callable[[str], None]


class RestreamError(Exception):
    """The native camera could not be restreamed."""


def h264_only_offer(sdp: str) -> str:
    """Restrict the go2rtc offer's video media to H.264 for HomeKit.

    Ring can select H.265 when both codecs are offered, even when its
    answer also lists H.264. go2rtc then advertises an empty H.264 track
    to the RTSP consumer. Keep the original payload IDs, H.264 profiles,
    media sections and ICE/DTLS attributes; do not rewrite the answer.
    """
    lines = sdp.splitlines()
    video_sections = [i for i, line in enumerate(lines) if line.startswith("m=video ")]
    if len(video_sections) != 1:
        raise RestreamError("Expected one video media section")
    start = video_sections[0]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("m=")),
        len(lines),
    )
    fields = lines[start].split()
    h264_payloads = {
        match[1]
        for line in lines[start + 1 : end]
        if (match := re.fullmatch(r"a=rtpmap:(\d+) H264/90000", line, re.IGNORECASE))
    }
    formats = [payload for payload in fields[3:] if payload in h264_payloads]
    if not formats:
        raise RestreamError("No H.264 video codec in the offer")
    video = [" ".join([*fields[:3], *formats])]
    for line in lines[start + 1 : end]:
        # Attributes referring to removed payloads must be removed too.
        # In particular, keep the wildcard feedback and all transport attributes.
        if (
            match := re.match(r"a=(?:rtpmap|fmtp|rtcp-fb):(\d+)(?:\s|$)", line)
        ) and match[1] not in formats:
            continue
        video.append(line)
    return "\r\n".join([*lines[:start], *video, *lines[end:]]) + "\r\n"


def bundle_mline_index(sdp: str) -> int:
    """Find the m-line index of the bundled ICE transport.

    The go2rtc source protocol sends a bare candidate string, not an
    RTCIceCandidateInit with a media identifier. Only a single bundled
    transport can therefore be mapped unambiguously to Ring.
    """
    media: list[str | None] = []
    bundle: list[str] = []
    for line in sdp.splitlines():
        if line.startswith("m="):
            media.append(None)
        elif line.startswith("a=mid:") and media:
            media[-1] = line.removeprefix("a=mid:")
        elif line.startswith("a=group:BUNDLE "):
            if bundle:
                raise RestreamError("Multiple BUNDLE groups are unsupported")
            bundle = line.removeprefix("a=group:BUNDLE ").split()
    if not media:
        raise RestreamError("Offer has no media sections")
    if len(media) == 1:
        return 0
    if (
        not bundle
        or None in media
        or len(set(media)) != len(media)
        or len(bundle) != len(media)
        or set(bundle) != set(media)
    ):
        raise RestreamError("Offer must use one BUNDLE transport")
    return media.index(bundle[0])


async def _send_signaling(
    ws: web.WebSocketResponse,
    outgoing: asyncio.Queue[tuple[str, str]],
    answered: asyncio.Event,
) -> None:
    """Send the SDP answer before any queued ICE candidates."""
    early_candidates: list[str] = []
    async with asyncio.timeout(_HANDSHAKE_TIMEOUT) as handshake:
        while True:
            kind, value = await outgoing.get()
            if kind == "error":
                await ws.send_json({"type": "error", "value": value})
                await ws.close()
                return
            if kind == "candidate" and not answered.is_set():
                if len(early_candidates) >= _MAX_CANDIDATES:
                    raise RestreamError("Too many pre-answer candidates")
                early_candidates.append(value)
                continue
            await ws.send_json({"type": f"webrtc/{kind}", "value": value})
            if kind == "answer":
                answered.set()
                handshake.reschedule(None)
                for candidate in early_candidates:
                    await ws.send_json({"type": "webrtc/candidate", "value": candidate})
                early_candidates.clear()


class NativeWebRTCRestream:
    """Register one ephemeral, loopback-only go2rtc source.

    go2rtc connects to the WebSocket only when an RTSP consumer requests
    media. Its source WebSocket is normally closed after ICE connects.
    The native camera session remains owned by this lease, not that socket.
    """

    def __init__(
        self,
        *,
        api_session: ClientSession,
        api_url: str,
        rtsp_port: int,
        offer: Offer,
        candidate: Candidate,
        close_session: CloseSession,
    ) -> None:
        """Initialize the restream lease without opening the camera."""
        self._api_session = api_session
        self._api_url = api_url.rstrip("/") + "/api/streams"
        self._offer = offer
        self._candidate = candidate
        self._close_session = close_session
        self._password = token_hex(32)
        self._auth = encode_basic_auth("ha", self._password)
        self._name = "ha_native_" + token_hex(24)
        self._rtsp_port = rtsp_port
        self._runner: web.AppRunner | None = None
        self._ws: web.WebSocketResponse | None = None
        self._session_id: str | None = None
        self._registration_attempted = False
        self._closed = False
        self._close_lock = asyncio.Lock()

    @property
    def rtsp_url(self) -> str:
        """Return the local FFmpeg input for this lease."""
        if not self._registration_attempted or self._closed:
            raise RestreamError("Restream is not active")
        return f"rtsp://127.0.0.1:{self._rtsp_port}/{self._name}"

    async def start(self) -> Self:
        """Register a source without starting a Ring live session."""
        if self._closed or self._runner is not None:
            raise RestreamError("Restream cannot be started twice")
        app = web.Application()
        app.router.add_get("/signal", self._handle_ws)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        try:
            await self._runner.setup()
            site = web.TCPSite(self._runner, "127.0.0.1", 0)
            await site.start()
            port = self._runner.addresses[0][1]
            # This is an ephemeral local credential, never a Ring token.
            producer = f"webrtc:ws://ha:{self._password}@127.0.0.1:{port}/signal"
            self._registration_attempted = True
            try:
                async with asyncio.timeout(_API_TIMEOUT):
                    async with self._api_session.put(
                        self._api_url,
                        params={"name": self._name, "src": producer},
                    ) as response:
                        if not 200 <= response.status < 300:
                            raise RestreamError("go2rtc rejected the source")
            except (ClientError, OSError, TimeoutError) as err:
                raise RestreamError("go2rtc source registration failed") from err
        except BaseException:
            await self.close()
            raise
        return self

    def _end_native_session(self) -> None:
        """Close a started native camera session exactly once."""
        if (session_id := self._session_id) is not None:
            self._session_id = None
            self._close_session(session_id)

    async def _remove_source(self) -> None:
        """Retry transient source removal failures within a bounded time."""
        for attempt in range(_REMOVE_ATTEMPTS):
            try:
                async with asyncio.timeout(_REMOVE_TIMEOUT):
                    async with self._api_session.delete(
                        self._api_url, params={"src": self._name}
                    ) as response:
                        if 200 <= response.status < 300 or response.status == 404:
                            self._registration_attempted = False
                            return
                        if response.status < 500 and response.status != 429:
                            break
            except ClientError, OSError, RuntimeError, TimeoutError:
                pass
            if attempt < _REMOVE_ATTEMPTS - 1:
                await asyncio.sleep(_REMOVE_RETRY_DELAY)
        _LOGGER.warning("Unable to remove native restream")

    async def close(self) -> None:
        """Revoke signaling, close the native session and remove the source."""
        async with self._close_lock:
            try:
                if not self._closed:
                    self._closed = True
                    try:
                        try:
                            if self._ws is not None:
                                await self._ws.close()
                        finally:
                            if self._runner is not None:
                                await self._runner.cleanup()
                    finally:
                        self._end_native_session()
            finally:
                if self._registration_attempted:
                    await self._remove_source()

    async def _receive_signaling(
        self,
        ws: web.WebSocketResponse,
        answered: asyncio.Event,
        session_id: str,
        emit: Signal,
    ) -> None:
        """Handle the native camera offer and ICE candidates."""
        mline_index: int | None = None
        pending_candidates: list[str] = []
        while not ws.closed:
            # The sender enforces the answer deadline, including an idle socket.
            message = await ws.receive()
            if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED}:
                return
            if message.type == WSMsgType.ERROR and answered.is_set():
                return
            if message.type != WSMsgType.TEXT:
                raise RestreamError("Expected text signaling")
            payload = message.json()
            if not isinstance(payload, dict) or not isinstance(
                value := payload.get("value"), str
            ):
                raise RestreamError("Invalid signaling message")
            match payload.get("type"):
                case "webrtc/offer":
                    if self._session_id is not None:
                        raise RestreamError("Duplicate WebRTC offer")
                    mline_index = bundle_mline_index(value)
                    value = h264_only_offer(value)
                    self._session_id = session_id
                    async with asyncio.timeout(_HANDSHAKE_TIMEOUT):
                        await self._offer(value, session_id, emit)
                    for early_candidate in pending_candidates:
                        await self._candidate(session_id, early_candidate, mline_index)
                    pending_candidates.clear()
                case "webrtc/candidate":
                    if not value:
                        continue
                    if mline_index is None:
                        if len(pending_candidates) >= _MAX_CANDIDATES:
                            raise RestreamError("Too many pre-offer candidates")
                        pending_candidates.append(value)
                    else:
                        await self._candidate(session_id, value, mline_index)
                case _:
                    raise RestreamError("Unsupported signaling message")

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        """Translate go2rtc signaling into the native camera API."""
        # Reject cross-origin browser connections, even from localhost.
        if request.headers.get("Origin"):
            raise web.HTTPForbidden
        if not compare_digest(
            request.headers.get("Authorization", "").encode(), self._auth.encode()
        ):
            raise web.HTTPUnauthorized(
                headers={"WWW-Authenticate": 'Basic realm="go2rtc restream"'}
            )
        if self._closed or self._ws is not None:
            raise web.HTTPConflict
        ws = self._ws = web.WebSocketResponse(timeout=2, max_msg_size=1024 * 1024)
        try:
            await ws.prepare(request)
        except BaseException:
            self._ws = None
            raise
        self._end_native_session()
        outgoing: asyncio.Queue[tuple[str, str]] = asyncio.Queue(_MAX_CANDIDATES)
        answered = asyncio.Event()
        failed = False
        completed = False
        session_id = uuid4().hex

        def emit(kind: str, value: str) -> None:
            """Queue native signaling messages."""
            nonlocal failed
            if self._closed or ws.closed or failed:
                return
            if kind not in {"answer", "candidate", "error"}:
                return
            if kind == "error" or outgoing.full():
                failed = True
                while not outgoing.empty():
                    outgoing.get_nowait()
                outgoing.put_nowait(("error", "Camera signaling failed"))
            else:
                outgoing.put_nowait((kind, value))

        async def send_until_closed() -> None:
            """Handle signaling failures without retaining the native session."""
            nonlocal failed
            try:
                await _send_signaling(ws, outgoing, answered)
            except RestreamError, TimeoutError:
                failed = True
                await ws.close()
            except ClientError, OSError:
                # go2rtc closes its socket when ICE connects.
                failed = failed or not answered.is_set()
                await ws.close()

        sender = asyncio.create_task(send_until_closed())
        try:
            await self._receive_signaling(ws, answered, session_id, emit)
            completed = True
        except ClientError, RestreamError, JSONDecodeError, TimeoutError, OSError:
            _LOGGER.debug("Native camera signaling failed")
        finally:
            sender.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await sender
                await ws.close()
            finally:
                self._ws = None
                self._finish_signaling(
                    session_id, failed or not completed or not answered.is_set()
                )
        return ws

    def _finish_signaling(self, session_id: str, failed: bool) -> None:
        """End failed sessions while preserving a connected RTSP consumer."""
        if self._session_id == session_id and (failed or self._closed):
            self._end_native_session()
