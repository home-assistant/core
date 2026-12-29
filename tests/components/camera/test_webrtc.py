"""Test camera WebRTC."""

import asyncio
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from webrtc_models import RTCIceCandidate, RTCIceCandidateInit, RTCIceServer

from homeassistant.components.camera import (
    DOMAIN,
    Camera,
    CameraEntityFeature,
    CameraWebRTCProvider,
    StreamType,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCMessage,
    WebRTCProviderConfig,
    WebRTCReofferRefused,
    WebRTCSendMessage,
    async_register_webrtc_provider,
    get_camera_from_entity_id,
)
from homeassistant.components.web_rtc import async_register_ice_servers
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.core import HomeAssistant, callback
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from .common import STREAM_SOURCE, WEBRTC_ANSWER, SomeTestProvider

WEBRTC_OFFER = "v=0\r\n"
HLS_STREAM_SOURCE = "http://127.0.0.1/example.m3u"
TEST_INTEGRATION_DOMAIN = "test"


class Go2RTCProvider(SomeTestProvider):
    """go2rtc provider."""

    @property
    def domain(self) -> str:
        """Return the integration domain of the provider."""
        return "go2rtc"


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_async_register_webrtc_provider(
    hass: HomeAssistant,
) -> None:
    """Test registering a WebRTC provider."""
    camera = get_camera_from_entity_id(hass, "camera.demo_camera")
    assert camera.camera_capabilities.frontend_stream_types == {StreamType.HLS}

    provider = SomeTestProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    assert camera.camera_capabilities.frontend_stream_types == {
        StreamType.HLS,
        StreamType.WEB_RTC,
    }

    # Mark stream as unsupported
    provider._is_supported = False
    # Manually refresh the provider
    await camera.async_refresh_providers()

    assert camera.camera_capabilities.frontend_stream_types == {StreamType.HLS}

    # Mark stream as supported
    provider._is_supported = True
    # Manually refresh the provider
    await camera.async_refresh_providers()
    assert camera.camera_capabilities.frontend_stream_types == {
        StreamType.HLS,
        StreamType.WEB_RTC,
    }

    unregister()
    await hass.async_block_till_done()

    assert camera.camera_capabilities.frontend_stream_types == {StreamType.HLS}


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_async_register_webrtc_provider_twice(
    hass: HomeAssistant,
    register_test_provider: SomeTestProvider,
) -> None:
    """Test registering a WebRTC provider twice should raise."""
    with pytest.raises(ValueError, match="Provider already registered"):
        async_register_webrtc_provider(hass, register_test_provider)


async def test_async_register_webrtc_provider_camera_not_loaded(
    hass: HomeAssistant,
) -> None:
    """Test registering a WebRTC provider when camera is not loaded."""
    with pytest.raises(ValueError, match="Unexpected state, camera not loaded"):
        async_register_webrtc_provider(hass, SomeTestProvider())


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_get_client_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get WebRTC client config."""
    await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/webrtc/get_client_config", "entity_id": "camera.async"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "configuration": {
            "iceServers": [
                {
                    "urls": [
                        "stun:stun.home-assistant.io:3478",
                        "stun:stun.home-assistant.io:80",
                    ]
                },
            ],
        },
    }

    @callback
    def get_ice_server() -> list[RTCIceServer]:
        return [
            RTCIceServer(
                urls=["stun:example2.com", "turn:example2.com"],
                username="user",
                credential="pass",
            )
        ]

    async_register_ice_servers(hass, get_ice_server)

    await client.send_json_auto_id(
        {"type": "camera/webrtc/get_client_config", "entity_id": "camera.async"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "configuration": {
            "iceServers": [
                {
                    "urls": [
                        "stun:stun.home-assistant.io:3478",
                        "stun:stun.home-assistant.io:80",
                    ]
                },
                {
                    "urls": ["stun:example2.com", "turn:example2.com"],
                    "username": "user",
                    "credential": "pass",
                },
            ],
        },
    }


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_get_client_config_custom_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get WebRTC client config."""
    await async_process_ha_core_config(
        hass,
        {"webrtc": {"ice_servers": [{"url": "stun:custom_stun_server:3478"}]}},
    )

    await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/webrtc/get_client_config", "entity_id": "camera.async"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "configuration": {"iceServers": [{"urls": ["stun:custom_stun_server:3478"]}]},
    }


@pytest.mark.usefixtures("mock_camera")
async def test_ws_get_client_config_no_rtc_camera(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get WebRTC client config."""
    await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/webrtc/get_client_config", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == {
        "code": "webrtc_get_client_config_failed",
        "message": (
            "Camera does not support WebRTC,"
            " frontend_stream_types={<StreamType.HLS: 'hls'>}"
        ),
    }


async def provide_webrtc_answer(stream_source: str, offer: str, stream_id: str) -> str:
    """Simulate an rtsp to webrtc provider."""
    assert stream_source == STREAM_SOURCE
    assert offer == WEBRTC_OFFER
    return WEBRTC_ANSWER


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_websocket_webrtc_offer(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test initiating a WebRTC stream with offer and answer."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": "camera.async",
            "offer": WEBRTC_OFFER,
        }
    )
    response = await client.receive_json()
    assert response["type"] == TYPE_RESULT
    assert response["success"]
    subscription_id = response["id"]

    # Session id
    response = await client.receive_json()
    assert response["id"] == subscription_id
    assert response["type"] == "event"
    assert response["event"]["type"] == "session"

    # Answer
    response = await client.receive_json()
    assert response["id"] == subscription_id
    assert response["type"] == "event"
    assert response["event"] == {
        "type": "answer",
        "answer": WEBRTC_ANSWER,
    }

    # Unsubscribe/Close session
    await client.send_json_auto_id(
        {
            "type": "unsubscribe_events",
            "subscription": subscription_id,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]


@pytest.mark.filterwarnings(
    "ignore:Using RTCIceCandidate is deprecated. Use RTCIceCandidateInit instead"
)
@pytest.mark.usefixtures("mock_stream_source", "mock_camera")
async def test_websocket_webrtc_offer_webrtc_provider_deprecated(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_test_provider: SomeTestProvider,
) -> None:
    """Test initiating a WebRTC stream with a deprecated provider."""
    await _test_websocket_webrtc_offer_webrtc_provider(
        hass,
        hass_ws_client,
        register_test_provider,
        WebRTCCandidate(RTCIceCandidate("candidate")),
        {"type": "candidate", "candidate": {"candidate": "candidate"}},
    )


@pytest.mark.parametrize(
    ("message", "expected_frontend_message"),
    [
        (
            WebRTCCandidate(RTCIceCandidateInit("candidate")),
            {
                "type": "candidate",
                "candidate": {"candidate": "candidate", "sdpMLineIndex": 0},
            },
        ),
        (
            WebRTCError("webrtc_offer_failed", "error"),
            {"type": "error", "code": "webrtc_offer_failed", "message": "error"},
        ),
        (WebRTCAnswer("answer"), {"type": "answer", "answer": "answer"}),
    ],
    ids=["candidate", "error", "answer"],
)
@pytest.mark.usefixtures("mock_stream_source", "mock_camera")
async def test_websocket_webrtc_offer_webrtc_provider(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_test_provider: SomeTestProvider,
    message: WebRTCMessage,
    expected_frontend_message: dict[str, Any],
) -> None:
    """Test initiating a WebRTC stream with a webrtc provider."""
    await _test_websocket_webrtc_offer_webrtc_provider(
        hass,
        hass_ws_client,
        register_test_provider,
        message,
        expected_frontend_message,
    )


async def _test_websocket_webrtc_offer_webrtc_provider(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_test_provider: SomeTestProvider,
    message: WebRTCMessage,
    expected_frontend_message: dict[str, Any],
) -> None:
    """Test initiating a WebRTC stream with a webrtc provider."""
    client = await hass_ws_client(hass)
    with (
        patch.object(
            register_test_provider, "async_handle_async_webrtc_offer", autospec=True
        ) as mock_async_handle_async_webrtc_offer,
        patch.object(
            register_test_provider, "async_close_session", autospec=True
        ) as mock_async_close_session,
    ):
        await client.send_json_auto_id(
            {
                "type": "camera/webrtc/offer",
                "entity_id": "camera.demo_camera",
                "offer": WEBRTC_OFFER,
            }
        )
        response = await client.receive_json()
        assert response["type"] == TYPE_RESULT
        assert response["success"]
        subscription_id = response["id"]
        mock_async_handle_async_webrtc_offer.assert_called_once()
        assert mock_async_handle_async_webrtc_offer.call_args[0][1] == WEBRTC_OFFER
        send_message: WebRTCSendMessage = (
            mock_async_handle_async_webrtc_offer.call_args[0][3]
        )

        # Session id
        response = await client.receive_json()
        assert response["id"] == subscription_id
        assert response["type"] == "event"
        assert response["event"]["type"] == "session"
        session_id = response["event"]["session_id"]

        send_message(message)

        response = await client.receive_json()
        assert response["id"] == subscription_id
        assert response["type"] == "event"
        assert response["event"] == expected_frontend_message

        # Unsubscribe/Close session
        await client.send_json_auto_id(
            {
                "type": "unsubscribe_events",
                "subscription": subscription_id,
            }
        )
        msg = await client.receive_json()
        assert msg["success"]
        mock_async_close_session.assert_called_once_with(session_id)


async def test_websocket_webrtc_offer_invalid_entity(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test WebRTC with a camera entity that does not exist."""
    await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": "camera.does_not_exist",
            "offer": WEBRTC_OFFER,
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "home_assistant_error",
        "message": "Camera camera.does_not_exist not found",
        "translation_key": "camera_not_found",
        "translation_domain": "camera",
        "translation_placeholders": {"entity_id": "camera.does_not_exist"},
    }


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_websocket_webrtc_offer_missing_offer(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test WebRTC stream with missing required fields."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": "camera.demo_camera",
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"


@pytest.mark.usefixtures("mock_camera")
async def test_websocket_webrtc_offer_invalid_stream_type(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test WebRTC initiating for a camera with a different stream_type."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": "camera.demo_camera",
            "offer": WEBRTC_OFFER,
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "webrtc_offer_failed",
        "message": (
            "Camera does not support WebRTC,"
            " frontend_stream_types={<StreamType.HLS: 'hls'>}"
        ),
    }


@pytest.fixture(name="mock_hls_stream_source")
async def mock_hls_stream_source_fixture() -> AsyncGenerator[AsyncMock]:
    """Fixture to create an HLS stream source."""
    with patch(
        "homeassistant.components.camera.Camera.stream_source",
        return_value=HLS_STREAM_SOURCE,
    ) as mock_hls_stream_source:
        yield mock_hls_stream_source


@pytest.mark.parametrize(
    ("frontend_candidate", "expected_candidate"),
    [
        (
            {"candidate": "candidate", "sdpMLineIndex": 0},
            RTCIceCandidateInit("candidate"),
        ),
        (
            {"candidate": "candidate", "sdpMLineIndex": 1},
            RTCIceCandidateInit("candidate", sdp_m_line_index=1),
        ),
        (
            {"candidate": "candidate", "sdpMid": "1"},
            RTCIceCandidateInit("candidate", sdp_mid="1"),
        ),
    ],
    ids=["candidate", "candidate-mline-index", "candidate-mid"],
)
@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_candidate(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    frontend_candidate: dict[str, Any],
    expected_candidate: RTCIceCandidateInit,
) -> None:
    """Test ws webrtc candidate command."""
    client = await hass_ws_client(hass)
    session_id = "session_id"
    with patch.object(
        get_camera_from_entity_id(hass, "camera.async"), "async_on_webrtc_candidate"
    ) as mock_on_webrtc_candidate:
        await client.send_json_auto_id(
            {
                "type": "camera/webrtc/candidate",
                "entity_id": "camera.async",
                "session_id": session_id,
                "candidate": frontend_candidate,
            }
        )
        response = await client.receive_json()
        assert response["type"] == TYPE_RESULT
        assert response["success"]
        mock_on_webrtc_candidate.assert_called_once_with(session_id, expected_candidate)


@pytest.mark.parametrize(
    ("message", "expected_error_msg"),
    [
        (
            {"sdpMLineIndex": 0},
            (
                'Field "candidate" of type str is missing in'
                " RTCIceCandidateInit instance"
                " at 'candidate'."
                " Got {'sdpMLineIndex': 0}"
            ),
        ),
        (
            {"candidate": "candidate", "sdpMLineIndex": -1},
            (
                "sdpMLineIndex must be greater than or equal"
                " to 0 at 'candidate'."
                " Got {'candidate':"
                " 'candidate', 'sdpMLineIndex': -1}"
            ),
        ),
    ],
    ids=[
        "candidate missing",
        "spd_mline_index smaller than 0",
    ],
)
@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_candidate_invalid_candidate_message(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    message: dict,
    expected_error_msg: str,
) -> None:
    """Test ws WebRTC candidate command for a camera with a different stream_type."""
    client = await hass_ws_client(hass)
    with patch("homeassistant.components.camera.Camera.async_on_webrtc_candidate"):
        await client.send_json_auto_id(
            {
                "type": "camera/webrtc/candidate",
                "entity_id": "camera.async",
                "session_id": "session_id",
                "candidate": message,
            }
        )
        response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "invalid_format",
        "message": expected_error_msg,
    }


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_candidate_not_supported(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test ws webrtc candidate command is raising if not supported."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": "camera.async_no_candidate",
            "session_id": "session_id",
            "candidate": {"candidate": "candidate"},
        }
    )
    response = await client.receive_json()
    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "home_assistant_error",
        "message": "Cannot handle WebRTC candidate",
    }


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_ws_webrtc_candidate_webrtc_provider(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_test_provider: SomeTestProvider,
) -> None:
    """Test ws webrtc candidate command with WebRTC provider."""
    with patch.object(
        register_test_provider, "async_on_webrtc_candidate"
    ) as mock_on_webrtc_candidate:
        client = await hass_ws_client(hass)
        session_id = "session_id"
        candidate = "candidate"
        await client.send_json_auto_id(
            {
                "type": "camera/webrtc/candidate",
                "entity_id": "camera.demo_camera",
                "session_id": session_id,
                "candidate": {"candidate": candidate, "sdpMLineIndex": 1},
            }
        )
        response = await client.receive_json()
        assert response["type"] == TYPE_RESULT
        assert response["success"]
        mock_on_webrtc_candidate.assert_called_once_with(
            session_id, RTCIceCandidateInit(candidate, sdp_m_line_index=1)
        )


async def test_ws_webrtc_candidate_invalid_entity(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test ws WebRTC candidate command with a camera entity that does not exist."""
    await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": "camera.does_not_exist",
            "session_id": "session_id",
            "candidate": {"candidate": "candidate"},
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "home_assistant_error",
        "message": "Camera camera.does_not_exist not found",
        "translation_key": "camera_not_found",
        "translation_domain": "camera",
        "translation_placeholders": {"entity_id": "camera.does_not_exist"},
    }


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_canidate_missing_candidate(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test ws WebRTC candidate command with missing required fields."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": "camera.async",
            "session_id": "session_id",
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"


@pytest.mark.usefixtures("mock_camera")
async def test_ws_webrtc_candidate_invalid_stream_type(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test ws WebRTC candidate command for a camera with a different stream_type."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": "camera.demo_camera",
            "session_id": "session_id",
            "candidate": {"candidate": "candidate"},
        }
    )
    response = await client.receive_json()

    assert response["type"] == TYPE_RESULT
    assert not response["success"]
    assert response["error"] == {
        "code": "webrtc_candidate_failed",
        "message": (
            "Camera does not support WebRTC,"
            " frontend_stream_types={<StreamType.HLS: 'hls'>}"
        ),
    }


async def test_webrtc_provider_optional_interface(hass: HomeAssistant) -> None:
    """Test optional interface for WebRTC provider."""

    class OnlyRequiredInterfaceProvider(CameraWebRTCProvider):
        """Test provider."""

        @property
        def domain(self) -> str:
            """Return the domain of the provider."""
            return "test"

        @callback
        def async_is_supported(self, stream_source: str) -> bool:
            """Determine if the provider supports the stream source."""
            return True

        async def async_handle_async_webrtc_offer(
            self,
            camera: Camera,
            offer_sdp: str,
            session_id: str,
            send_message: WebRTCSendMessage,
        ) -> None:
            """Handle the WebRTC offer and return the answer via the provided callback.

            Return value determines if the offer was handled successfully.
            """
            send_message(WebRTCAnswer(answer="answer"))

        async def async_on_webrtc_candidate(
            self, session_id: str, candidate: RTCIceCandidateInit
        ) -> None:
            """Handle the WebRTC candidate."""

    camera = Mock()
    provider = OnlyRequiredInterfaceProvider()
    # Call all interface methods
    assert provider.async_is_supported("stream_source") is True
    await provider.async_handle_async_webrtc_offer(
        camera, "offer_sdp", "session_id", Mock()
    )
    await provider.async_on_webrtc_candidate(
        "session_id", RTCIceCandidateInit("candidate")
    )
    provider.async_close_session("session_id")
    # Call optional methods to verify they do not raise exceptions
    await provider.async_register_camera(camera)
    await provider.async_unregister_camera(camera)
    await provider.async_on_camera_prefs_update(camera)


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_unregisters_from_webrtc_provider_on_removal(
    hass: HomeAssistant,
    register_test_provider: SomeTestProvider,
) -> None:
    """Test camera unregisters from WebRTC provider when removed from hass."""
    camera = get_camera_from_entity_id(hass, "camera.demo_camera")

    # Verify the provider is registered
    assert camera.webrtc_provider is not None
    assert camera.webrtc_provider == register_test_provider

    with patch.object(
        register_test_provider, "async_unregister_camera", autospec=True
    ) as mock_unregister:
        await camera.async_remove()
        mock_unregister.assert_called_once_with(camera)
        assert camera.webrtc_provider is None


class ReofferProvider(SomeTestProvider):
    """Provider supporting WebRTC re-offer."""

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.send_message: WebRTCSendMessage
        self.reoffer_mock = AsyncMock()
        self.close_mock = Mock()

    @property
    def config(self) -> WebRTCProviderConfig:
        """Return the configuration of the provider."""
        return WebRTCProviderConfig(supports_reoffer=True)

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Handle the WebRTC offer without answering it."""
        self.send_message = send_message

    async def async_handle_webrtc_reoffer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Handle a WebRTC re-offer."""
        await self.reoffer_mock(camera, offer_sdp, session_id, send_message)

    @callback
    def async_close_session(self, session_id: str) -> None:
        """Close the session."""
        self.close_mock(session_id)


@pytest.fixture(name="reoffer_provider")
async def reoffer_provider_fixture(
    hass: HomeAssistant, mock_camera: None, mock_stream_source: Mock
) -> ReofferProvider:
    """Register a provider supporting re-offer."""
    await async_setup_component(hass, DOMAIN, {})
    provider = ReofferProvider()
    async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    return provider


async def _open_session(client: MockHAClientWebSocket, entity_id: str) -> str:
    """Open a session and return its id."""
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": entity_id,
            "offer": WEBRTC_OFFER,
        }
    )
    assert (await client.receive_json())["success"]
    return (await client.receive_json())["event"]["session_id"]


async def _open_answered_session(
    client: MockHAClientWebSocket, provider: ReofferProvider
) -> str:
    """Open a session whose offer the provider answers and return its id."""
    session_id = await _open_session(client, "camera.demo_camera")
    provider.send_message(WebRTCAnswer(WEBRTC_ANSWER))
    response = await client.receive_json()
    assert response["event"] == {"type": "answer", "answer": WEBRTC_ANSWER}
    return session_id


async def _send_reoffer(
    client: MockHAClientWebSocket,
    session_id: str = "session_id",
    entity_id: str = "camera.demo_camera",
) -> None:
    """Send a re-offer without waiting for its result."""
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/reoffer",
            "entity_id": entity_id,
            "session_id": session_id,
            "offer": "reoffer",
        }
    )


async def test_ws_webrtc_reoffer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test the answer to a re-offer is only the result of its command."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    async def answer(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCCandidate(RTCIceCandidateInit("candidate")))
        reoffer_provider.send_message(WebRTCAnswer("new_answer"))

    reoffer_provider.reoffer_mock.side_effect = answer
    await _send_reoffer(client, session_id)

    # Candidates are still relayed to the session
    response = await client.receive_json()
    assert response["event"]["type"] == "candidate"
    response = await client.receive_json()
    assert response["type"] == TYPE_RESULT
    assert response["result"] == {"answer": "new_answer"}
    reoffer_provider.reoffer_mock.assert_awaited_once_with(
        get_camera_from_entity_id(hass, "camera.demo_camera"),
        "reoffer",
        session_id,
        reoffer_provider.send_message,
    )

    await _send_reoffer(client, session_id)
    assert (await client.receive_json())["event"]["type"] == "candidate"
    assert (await client.receive_json())["result"] == {"answer": "new_answer"}


async def _assert_session_closed(
    client: MockHAClientWebSocket,
    provider: ReofferProvider,
    session_id: str,
    event: dict[str, Any],
) -> None:
    """Assert the re-offer with id 2 failed and closed the session."""
    response = await client.receive_json()
    assert response["id"] == 1
    assert response["event"] == event
    response = await client.receive_json()
    assert response["id"] == 2
    assert response["error"]["code"] == "webrtc_session_closed"
    provider.close_mock.assert_called_once_with(session_id)

    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"
    provider.reoffer_mock.assert_awaited_once()

    # The camera is not told a second time
    await client.send_json_auto_id({"type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["success"]
    provider.close_mock.assert_called_once_with(session_id)


@pytest.mark.parametrize(
    ("error", "message", "log"),
    [
        pytest.param(
            HomeAssistantError("Connection lost"),
            "Connection lost",
            "Error handling WebRTC re-offer: Connection lost",
            id="expected",
        ),
        pytest.param(
            ValueError("bug"),
            "Unexpected error",
            "Unexpected error handling WebRTC re-offer",
            id="unexpected",
        ),
    ],
)
async def test_ws_webrtc_reoffer_raises(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    reoffer_provider: ReofferProvider,
    error: Exception,
    message: str,
    log: str,
) -> None:
    """Test an exception closes the session, as the re-offer may be applied."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)
    reoffer_provider.reoffer_mock.side_effect = error

    await _send_reoffer(client, session_id)

    await _assert_session_closed(
        client,
        reoffer_provider,
        session_id,
        {"type": "error", "code": "webrtc_reoffer_failed", "message": message},
    )
    assert log in caplog.text


async def test_ws_webrtc_reoffer_error_message(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test an error sent for a re-offer closes the session."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)
    cleaned_up = asyncio.Event()

    async def fail(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCError("ended", "Session ended"))
        await asyncio.sleep(0)
        cleaned_up.set()

    reoffer_provider.reoffer_mock.side_effect = fail
    await _send_reoffer(client, session_id)

    await _assert_session_closed(
        client,
        reoffer_provider,
        session_id,
        {"type": "error", "code": "ended", "message": "Session ended"},
    )
    # The camera ended the session itself, so its call is not cancelled
    assert cleaned_up.is_set()


async def test_ws_webrtc_reoffer_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test the session continues after a refused re-offer."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    async def refuse(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCReofferRefused("refused"))

    async def answer(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCAnswer("new_answer"))

    reoffer_provider.reoffer_mock.side_effect = refuse
    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["type"] == TYPE_RESULT
    assert response["error"] == {
        "code": "webrtc_reoffer_refused",
        "message": "The camera refused the WebRTC re-offer",
        "translation_domain": DOMAIN,
        "translation_key": "webrtc_reoffer_refused",
        "translation_placeholders": None,
    }
    reoffer_provider.close_mock.assert_not_called()

    reoffer_provider.reoffer_mock.side_effect = answer
    await _send_reoffer(client, session_id)
    assert (await client.receive_json())["result"] == {"answer": "new_answer"}


async def test_ws_webrtc_reoffer_fails_after_refusal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test the session continues if the camera fails after its refusal."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    async def refuse_and_fail(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCReofferRefused("refused"))
        raise HomeAssistantError("late")

    reoffer_provider.reoffer_mock.side_effect = refuse_and_fail
    for _ in range(2):
        await _send_reoffer(client, session_id)
        response = await client.receive_json()
        assert response["error"]["code"] == "webrtc_reoffer_refused"
    assert "Error handling WebRTC re-offer: late" in caplog.text
    reoffer_provider.close_mock.assert_not_called()


async def test_ws_webrtc_refused_without_reoffer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test a refusal without an open re-offer is ignored."""
    client = await hass_ws_client(hass)
    await _open_session(client, "camera.demo_camera")

    reoffer_provider.send_message(WebRTCReofferRefused("refused"))
    reoffer_provider.send_message(WebRTCAnswer(WEBRTC_ANSWER))

    response = await client.receive_json()
    assert response["event"] == {"type": "answer", "answer": WEBRTC_ANSWER}


async def test_ws_webrtc_first_offer_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test a refused first offer ends the session."""
    client = await hass_ws_client(hass)
    session_id = await _open_session(client, "camera.demo_camera")

    reoffer_provider.send_message(WebRTCError("code", "refused"))
    response = await client.receive_json()
    assert response["event"] == {"type": "error", "code": "code", "message": "refused"}

    # Without a re-offer every message is relayed
    reoffer_provider.send_message(WebRTCAnswer(WEBRTC_ANSWER))
    response = await client.receive_json()
    assert response["event"] == {"type": "answer", "answer": WEBRTC_ANSWER}

    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"
    reoffer_provider.reoffer_mock.assert_not_awaited()


async def test_ws_webrtc_offer_raises(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test an error of the camera for the first offer ends the session."""
    client = await hass_ws_client(hass)
    with patch.object(
        reoffer_provider,
        "async_handle_async_webrtc_offer",
        side_effect=HomeAssistantError("failed"),
    ):
        session_id = await _open_session(client, "camera.demo_camera")
        response = await client.receive_json()
    assert response["event"] == {
        "type": "error",
        "code": "webrtc_offer_failed",
        "message": "failed",
    }

    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"


async def test_ws_webrtc_reoffer_unsubscribed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test closing the session fails its re-offer and cancels the camera call."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def wait(*_: Any) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    reoffer_provider.reoffer_mock.side_effect = wait
    await _send_reoffer(client, session_id)
    await started.wait()

    await client.send_json_auto_id({"type": "unsubscribe_events", "subscription": 1})
    responses = [await client.receive_json(), await client.receive_json()]
    assert {response["id"]: response["success"] for response in responses} == {
        2: False,
        3: True,
    }
    await cancelled.wait()
    reoffer_provider.close_mock.assert_called_once_with(session_id)

    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"
    reoffer_provider.reoffer_mock.assert_awaited_once()


async def test_ws_webrtc_reoffer_unsubscribed_overlapping_calls(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test closing the session cancels all camera calls, also of older re-offers."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)
    cancelled: asyncio.Queue[None] = asyncio.Queue()

    async def answer_and_wait(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCAnswer("new_answer"))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.put_nowait(None)
            raise

    reoffer_provider.reoffer_mock.side_effect = answer_and_wait
    for _ in range(2):
        await _send_reoffer(client, session_id)
        assert (await client.receive_json())["result"] == {"answer": "new_answer"}

    await client.send_json_auto_id({"type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["success"]
    async with asyncio.timeout(1):
        await cancelled.get()
        await cancelled.get()


async def test_ws_webrtc_reoffer_pending(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test a re-offer is refused while an earlier offer is unanswered."""
    client = await hass_ws_client(hass)
    session_id = await _open_session(client, "camera.demo_camera")

    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_reoffer_refused"
    assert response["error"]["translation_key"] == "webrtc_reoffer_pending"
    reoffer_provider.reoffer_mock.assert_not_awaited()

    # The answer still belongs to the first offer
    reoffer_provider.send_message(WebRTCAnswer(WEBRTC_ANSWER))
    response = await client.receive_json()
    assert response["event"] == {"type": "answer", "answer": WEBRTC_ANSWER}

    await _send_reoffer(client, session_id)
    await _send_reoffer(client, session_id)
    response = await client.receive_json()
    assert response["id"] == 4
    assert response["error"]["code"] == "webrtc_reoffer_refused"
    assert response["error"]["translation_key"] == "webrtc_reoffer_pending"

    reoffer_provider.send_message(WebRTCAnswer("new_answer"))
    response = await client.receive_json()
    assert response["id"] == 3
    assert response["result"] == {"answer": "new_answer"}


async def test_ws_webrtc_reoffer_timeout(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test a re-offer without a reply closes the session."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    with patch("homeassistant.components.camera.webrtc._REOFFER_TIMEOUT", 0.01):
        await _send_reoffer(client, session_id)
        await _assert_session_closed(
            client,
            reoffer_provider,
            session_id,
            {
                "type": "error",
                "code": "webrtc_reoffer_failed",
                "message": "The camera did not answer the re-offer in time",
            },
        )


async def test_ws_webrtc_reoffer_fails_after_answer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test an error after the answer does not fail a newer re-offer."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)
    release = asyncio.Event()
    failed = asyncio.Event()

    async def answer_and_fail_late(*_: Any) -> None:
        reoffer_provider.send_message(WebRTCAnswer("first_answer"))
        await release.wait()
        failed.set()
        raise HomeAssistantError("late")

    reoffer_provider.reoffer_mock.side_effect = answer_and_fail_late
    await _send_reoffer(client, session_id)
    assert (await client.receive_json())["result"] == {"answer": "first_answer"}

    started = asyncio.Event()

    async def start(*_: Any) -> None:
        started.set()

    reoffer_provider.reoffer_mock.side_effect = start
    await _send_reoffer(client, session_id)
    await started.wait()
    release.set()
    await failed.wait()
    await hass.async_block_till_done()

    reoffer_provider.send_message(WebRTCAnswer("second_answer"))
    assert (await client.receive_json())["result"] == {"answer": "second_answer"}
    reoffer_provider.close_mock.assert_not_called()


@pytest.mark.usefixtures("reoffer_provider")
async def test_ws_webrtc_reoffer_unknown_session(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a re-offer for an unknown session fails."""
    client = await hass_ws_client(hass)
    await _send_reoffer(client)

    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"


async def test_ws_webrtc_reoffer_other_camera(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test a re-offer for the session of another camera fails."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    other_entity_id = "camera.demo_camera_without_stream"
    other_camera = get_camera_from_entity_id(hass, other_entity_id)
    other_camera._attr_supported_features = CameraEntityFeature.STREAM
    await other_camera.async_refresh_providers()

    await _send_reoffer(client, session_id, other_entity_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"
    reoffer_provider.reoffer_mock.assert_not_awaited()


async def test_ws_webrtc_reoffer_other_connection(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    reoffer_provider: ReofferProvider,
) -> None:
    """Test only the connection that opened the session can send a re-offer."""
    client = await hass_ws_client(hass)
    session_id = await _open_answered_session(client, reoffer_provider)

    other_client = await hass_ws_client(hass)
    await _send_reoffer(other_client, session_id)
    response = await other_client.receive_json()
    assert response["error"]["code"] == "webrtc_session_closed"
    reoffer_provider.reoffer_mock.assert_not_awaited()


async def _assert_reoffer_not_supported(
    client: MockHAClientWebSocket, entity_id: str
) -> None:
    """Assert a re-offer is refused in a session of a camera without support."""
    session_id = await _open_session(client, entity_id)
    assert (await client.receive_json())["event"]["type"] == "answer"

    await _send_reoffer(client, session_id, entity_id)
    response = await client.receive_json()
    assert response["error"]["code"] == "webrtc_reoffer_refused"
    assert response["error"]["translation_key"] == "webrtc_reoffer_not_supported"


@pytest.mark.usefixtures("mock_camera", "mock_stream_source", "register_test_provider")
async def test_ws_webrtc_reoffer_provider_not_supported(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a re-offer is refused when the provider does not support it."""
    client = await hass_ws_client(hass)
    await _assert_reoffer_not_supported(client, "camera.demo_camera")


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_reoffer_native(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test re-offer for a native WebRTC camera overriding the handler."""
    client = await hass_ws_client(hass)
    session_id = await _open_session(client, "camera.async_reoffer")
    response = await client.receive_json()
    assert response["event"] == {"type": "answer", "answer": WEBRTC_ANSWER}

    await _send_reoffer(client, session_id, "camera.async_reoffer")

    assert (await client.receive_json())["result"] == {"answer": "native_answer"}


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_ws_webrtc_reoffer_native_not_supported(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a re-offer is refused for a native WebRTC camera without the handler."""
    client = await hass_ws_client(hass)
    await _assert_reoffer_not_supported(client, "camera.async")


async def test_default_provider_reoffer() -> None:
    """Test the default provider does not support re-offer."""
    provider = SomeTestProvider()

    assert not provider.config.supports_reoffer
    with pytest.raises(HomeAssistantError, match="re-offer is not supported"):
        await provider.async_handle_webrtc_reoffer(
            Mock(), WEBRTC_OFFER, "session_id", Mock()
        )


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_reoffer_without_provider(hass: HomeAssistant) -> None:
    """Test the camera rejects a re-offer without a provider."""
    await async_setup_component(hass, DOMAIN, {})
    cam = get_camera_from_entity_id(hass, "camera.demo_camera")

    with pytest.raises(HomeAssistantError, match="does not support WebRTC re-offer"):
        await cam.async_handle_webrtc_reoffer(WEBRTC_OFFER, "session_id", Mock())


@pytest.mark.parametrize(
    ("provider_class", "expected"),
    [
        pytest.param(ReofferProvider, True, id="supported"),
        pytest.param(SomeTestProvider, False, id="not_supported"),
    ],
)
@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_capabilities_webrtc_reoffer_provider(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    provider_class: type[CameraWebRTCProvider],
    expected: bool,
) -> None:
    """Test the webrtc_reoffer capability follows the provider."""
    await async_setup_component(hass, DOMAIN, {})
    async_register_webrtc_provider(hass, provider_class())
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/capabilities", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()
    assert msg["result"]["webrtc_reoffer"] is expected


@pytest.mark.parametrize(
    ("entity_id", "expected"),
    [
        pytest.param("camera.async_reoffer", True, id="overridden"),
        pytest.param("camera.async", False, id="not_overridden"),
    ],
)
@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_capabilities_webrtc_reoffer_native(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    expected: bool,
) -> None:
    """Test the webrtc_reoffer capability of a native WebRTC camera."""
    # A native WebRTC camera must ignore the provider's support
    async_register_webrtc_provider(hass, ReofferProvider())
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/capabilities", "entity_id": entity_id}
    )
    msg = await client.receive_json()
    assert msg["result"]["webrtc_reoffer"] is expected
