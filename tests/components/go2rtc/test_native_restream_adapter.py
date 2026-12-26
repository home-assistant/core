"""Test the adapter between go2rtc and native Ring WebRTC."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, call, patch

from awesomeversion import AwesomeVersion
from go2rtc_client.exceptions import Go2RtcClientError
import pytest
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.components.go2rtc import async_create_ring_restream
from homeassistant.components.go2rtc.native_restream import RestreamError
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

ENTITY_ID = "camera.ring"


@pytest.fixture
def ring_camera() -> Generator[Mock]:
    """Mock a native Ring camera and its signaling methods."""
    camera = Mock()
    camera.platform.platform_name = "ring"
    camera.available = True
    camera.supported_features = CameraEntityFeature.STREAM
    camera.async_handle_async_webrtc_offer = AsyncMock()
    camera.async_on_webrtc_candidate = AsyncMock()
    with patch(
        "homeassistant.components.go2rtc.get_camera_from_entity_id",
        return_value=camera,
    ):
        yield camera


@pytest.fixture
def restream_factory() -> Generator[Mock]:
    """Mock the local RTSP lease and its startup."""
    with patch(
        "homeassistant.components.go2rtc.NativeWebRTCRestream",
        autospec=True,
    ) as factory:
        factory.return_value.start.return_value = factory.return_value
        yield factory


@pytest.fixture
def safe_go2rtc(init_integration: None, rest_client: AsyncMock) -> None:
    """Mock a managed server with synchronized source removal."""
    rest_client.validate_server_version.return_value = AwesomeVersion("1.11.0")


@pytest.mark.usefixtures("safe_go2rtc")
async def test_ring_signaling(
    hass: HomeAssistant, ring_camera: Mock, restream_factory: Mock
) -> None:
    """Forward signaling to and from the native camera session."""

    async def send_messages(sdp: str, session_id: str, send: WebRTCSendMessage) -> None:
        assert sdp == "offer"
        assert session_id == "session"
        send(WebRTCAnswer("answer"))
        send(
            WebRTCCandidate(RTCIceCandidateInit("candidate:remote", sdp_m_line_index=1))
        )
        send(WebRTCError("error", "private error"))

    ring_camera.async_handle_async_webrtc_offer.side_effect = send_messages
    lease = await async_create_ring_restream(hass, ENTITY_ID)
    assert lease is restream_factory.return_value

    kwargs = restream_factory.call_args.kwargs
    emit = Mock()
    await kwargs["offer"]("offer", "session", emit)
    assert emit.call_args_list == [
        call("answer", "answer"),
        call("candidate", "candidate:remote"),
        call("error", "Camera signaling failed"),
    ]
    await kwargs["candidate"]("session", "candidate:local", 1)
    ring_camera.async_on_webrtc_candidate.assert_awaited_once_with(
        "session", RTCIceCandidateInit("candidate:local", sdp_m_line_index=1)
    )
    kwargs["close_session"]("session")
    ring_camera.close_webrtc_session.assert_called_once_with("session")


@pytest.mark.usefixtures("safe_go2rtc")
@pytest.mark.parametrize(
    ("platform", "available", "features"),
    [
        ("other", True, CameraEntityFeature.STREAM),
        ("ring", False, CameraEntityFeature.STREAM),
        ("ring", True, CameraEntityFeature(0)),
    ],
)
async def test_unsupported_camera(
    hass: HomeAssistant,
    ring_camera: Mock,
    restream_factory: Mock,
    platform: str,
    available: bool,
    features: CameraEntityFeature,
) -> None:
    """Do not register an unsupported or unavailable camera."""
    ring_camera.platform.platform_name = platform
    ring_camera.available = available
    ring_camera.supported_features = features
    assert await async_create_ring_restream(hass, ENTITY_ID) is None
    restream_factory.assert_not_called()


async def test_unavailable_go2rtc(hass: HomeAssistant, restream_factory: Mock) -> None:
    """Do not register a source if the managed server is unavailable."""
    assert await async_create_ring_restream(hass, ENTITY_ID) is None
    restream_factory.assert_not_called()


@pytest.mark.usefixtures("safe_go2rtc", "ring_camera")
async def test_registration_failure(
    hass: HomeAssistant, restream_factory: Mock
) -> None:
    """Translate the lease startup error for the HomeKit consumer."""
    restream_factory.return_value.start.side_effect = RestreamError(
        "Registration failed"
    )
    with pytest.raises(HomeAssistantError, match="Registration failed"):
        await async_create_ring_restream(hass, ENTITY_ID)


@pytest.mark.usefixtures("init_integration", "ring_camera")
async def test_old_go2rtc_version(
    hass: HomeAssistant, rest_client: AsyncMock, restream_factory: Mock
) -> None:
    """Never use dynamic source registration on an unsafe server version."""
    rest_client.validate_server_version.return_value = AwesomeVersion("1.10.0")
    assert await async_create_ring_restream(hass, ENTITY_ID) is None
    restream_factory.assert_not_called()


@pytest.mark.usefixtures("safe_go2rtc", "ring_camera")
async def test_version_validation_failure(
    hass: HomeAssistant, rest_client: AsyncMock, restream_factory: Mock
) -> None:
    """Fail closed if the managed server version cannot be determined."""
    rest_client.validate_server_version.side_effect = Go2RtcClientError
    assert await async_create_ring_restream(hass, ENTITY_ID) is None
    restream_factory.assert_not_called()
