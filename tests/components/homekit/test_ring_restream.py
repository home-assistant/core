"""Integration test for the native Ring camera restream handoff."""

import asyncio
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, urlunsplit

from aiohttp import encode_basic_auth
from awesomeversion import AwesomeVersion
import pytest
from ring_doorbell.webrtcstream import RingWebRtcMessage

from homeassistant.components import go2rtc
from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.type_cameras import Camera
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .test_type_cameras import (
    _async_setup_endpoints,
    _async_start_streaming,
    _get_working_mock_ffmpeg,
    mock_audio_proxy,  # noqa: F401
    setup_homeassistant,  # noqa: F401
)

from tests.components.go2rtc.test_native_restream import (
    OFFER,
    RestreamHarness,
    restream,  # noqa: F401
)
from tests.components.ring.common import setup_platform
from tests.components.ring.conftest import (
    mock_ring_auth,  # noqa: F401
    mock_ring_client,  # noqa: F401
    mock_ring_devices,  # noqa: F401
    mock_ring_event_listener_class,  # noqa: F401
)
from tests.components.ring.device_mocks import FRONT_DOOR_DEVICE_ID


@pytest.mark.usefixtures("mock_ring_client", "socket_enabled")
async def test_homekit_ring_signaling(
    hass: HomeAssistant,
    run_driver: HomeDriver,
    restream: RestreamHarness,  # noqa: F811
    mock_ring_devices: Mock,  # noqa: F811
) -> None:
    """Start HomeKit live view and relay signaling to the actual Ring entity."""
    await setup_platform(hass, Platform.CAMERA)
    device = mock_ring_devices.get_device(FRONT_DOOR_DEVICE_ID)
    entity_id = "camera.front_door_live_view"
    assert hass.states.get(entity_id) is not None
    hass.data[go2rtc._DATA_GO2RTC] = go2rtc.Go2RtcConfig(
        restream.api_url, restream.client
    )
    hass.config.components.add("go2rtc")
    accessory = Camera(hass, run_driver, "Ring", entity_id, 2, {})
    accessory.run()
    ffmpeg_mock = _get_working_mock_ffmpeg()
    offer_received = asyncio.Event()
    ffmpeg_opened = asyncio.Event()
    candidate_received = asyncio.Event()

    async def open_ffmpeg(**kwargs: object) -> bool:
        ffmpeg_opened.set()
        return True

    async def receive_candidate(*args: object) -> None:
        candidate_received.set()

    async def receive_offer(*args: object, **kwargs: object) -> None:
        offer_received.set()

    device.generate_async_webrtc_stream.side_effect = receive_offer
    device.on_webrtc_candidate.side_effect = receive_candidate
    ffmpeg_mock.open.side_effect = open_ffmpeg

    try:
        with (
            patch("homeassistant.components.go2rtc.HA_MANAGED_URL", restream.api_url),
            patch(
                "homeassistant.components.go2rtc.Go2RtcRestClient.validate_server_version",
                return_value=AwesomeVersion("1.11.0"),
            ),
            patch(
                "homeassistant.components.homekit.type_cameras.HAFFmpeg",
                return_value=ffmpeg_mock,
            ),
            patch(
                "homeassistant.components.homekit.type_cameras.pid_is_alive",
                return_value=True,
            ),
        ):
            await _async_setup_endpoints(hass, accessory)
            await _async_start_streaming(hass, accessory)
            await asyncio.wait_for(ffmpeg_opened.wait(), timeout=5)
            name, producer = next(iter(restream.registered.items()))
            assert ffmpeg_mock.open.call_args.kwargs["input_source"] == (
                f"-rtsp_transport tcp -i rtsp://127.0.0.1:18554/{name}"
            )
            parsed = urlsplit(producer.removeprefix("webrtc:"))
            assert parsed.username is not None
            assert parsed.password is not None
            uri = urlunsplit(
                (
                    parsed.scheme,
                    f"{parsed.hostname}:{parsed.port}",
                    parsed.path,
                    "",
                    "",
                )
            )
            headers = {
                "Authorization": encode_basic_auth(parsed.username, parsed.password)
            }
            async with restream.client.ws_connect(uri, headers=headers) as ws:
                await ws.send_json({"type": "webrtc/offer", "value": OFFER})
                # The actual Ring camera entity forwards the offer to ring-doorbell.
                await asyncio.wait_for(offer_received.wait(), timeout=5)
                sdp, session_id, send = (
                    device.generate_async_webrtc_stream.call_args.args
                )
                assert "H264/90000" in sdp
                assert "H265/90000" not in sdp
                send(RingWebRtcMessage(answer="answer"))
                assert await ws.receive_json() == {
                    "type": "webrtc/answer",
                    "value": "answer",
                }
                await ws.send_json(
                    {"type": "webrtc/candidate", "value": "candidate:local"}
                )
                await asyncio.wait_for(candidate_received.wait(), timeout=5)
                send(
                    RingWebRtcMessage(candidate="candidate:remote", sdp_m_line_index=1)
                )
                assert await ws.receive_json() == {
                    "type": "webrtc/candidate",
                    "value": "candidate:remote",
                }
            device.on_webrtc_candidate.assert_awaited_once_with(
                session_id, "candidate:local", 1
            )
            device.sync_close_webrtc_stream.assert_not_called()
            await accessory.stop()
            device.sync_close_webrtc_stream.assert_called_once_with(session_id)
            assert not restream.registered
    finally:
        await accessory.stop()
        await hass.async_block_till_done()
        hass.config.components.remove("go2rtc")
        hass.data.pop(go2rtc._DATA_GO2RTC)
