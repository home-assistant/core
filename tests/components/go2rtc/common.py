"""Shared mocks for native WebRTC restreams."""

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit, urlunsplit

from aiohttp import ClientSession, encode_basic_auth, web

from homeassistant.components.go2rtc.native_restream import NativeWebRTCRestream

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

    async def application_info(self, request: web.Request) -> web.Response:
        """Return the managed server version."""
        return web.json_response({"version": "1.11.0"})

    async def schemes(self, request: web.Request) -> web.Response:
        """Return supported source schemes."""
        return web.json_response(["webrtc", "rtsp", "ffmpeg"])

    async def preloads(self, request: web.Request) -> web.Response:
        """Return the empty preload registry."""
        return web.json_response({})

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
        uri, auth = signaling_connection(source)
        return lease, uri, auth


def signaling_connection(source: str) -> tuple[str, dict[str, str]]:
    """Extract the go2rtc source URL and Basic auth headers."""
    parsed = urlsplit(source.removeprefix("webrtc:"))
    assert parsed.username is not None
    assert parsed.password is not None
    auth = {"Authorization": encode_basic_auth(parsed.username, parsed.password)}
    uri = urlunsplit(
        (parsed.scheme, f"{parsed.hostname}:{parsed.port}", parsed.path, "", "")
    )
    return uri, auth
