"""Test VoIP protocol."""

import asyncio
import contextlib
import io
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
import wave

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from voip_utils import CallInfo, RegistrationInfo
from voip_utils.sip import SipEndpoint

from homeassistant.components import (
    assist_pipeline,
    assist_satellite,
    conversation,
    intent,
    voip,
)

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.assist_satellite.entity import AssistSatelliteState
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.components.voip import HassVoipDatagramProtocol
from homeassistant.components.voip.assist_satellite import Tones, VoipAssistSatellite
from homeassistant.components.voip.devices import VoIPDevice, VoIPDevices
from homeassistant.components.voip.voip import PreRecordMessageProtocol, make_protocol
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from tests.components.tts.common import MockResultStream

_ONE_SECOND = 16000 * 2  # 16Khz 16-bit
_MEDIA_ID = "12345"


@pytest.fixture(autouse=True)
def mock_tts_cache_dir_autouse(mock_tts_cache_dir: Path) -> None:
    """Mock the TTS cache dir with empty dir."""


def _empty_wav(framerate=16000) -> bytes:
    """Return bytes of an empty WAV file."""
    with io.BytesIO() as wav_io:
        wav_file: wave.Wave_write = wave.open(wav_io, "wb")
        with wav_file:
            wav_file.setframerate(framerate)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)

        return wav_io.getvalue()


async def test_is_valid_call(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
) -> None:
    """Test that a call is now allowed from an unknown device."""
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    assert not protocol.is_valid_call(call_info)

    allowed_call_entity_id = entity_registry.async_get_entity_id(
        "switch", voip.DOMAIN, f"{voip_device.voip_id}-allow_call"
    )
    assert allowed_call_entity_id is not None
    state = hass.states.get(allowed_call_entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    # Allow calls
    hass.states.async_set(allowed_call_entity_id, STATE_ON)
    assert protocol.is_valid_call(call_info)


async def test_reload_waits_for_registration_save(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
) -> None:
    """Reload restores a registration even when its first save is still pending."""
    store = voip_devices.device_store
    save = store.async_update_device
    account = SipEndpoint("<sip:phone@home-assistant>")
    registration = RegistrationInfo(account, None, {}, ("192.168.1.210", 5060), 3600)
    unloading = asyncio.Event()
    config_entry.async_on_unload(unloading.set)

    async def save_during_unload(
        voip_id: str, contact: str | None, peer_host: str | None, incoming_only: bool
    ) -> None:
        await unloading.wait()
        await save(voip_id, contact, peer_host, incoming_only)

    with patch.object(store, "async_update_device", side_effect=save_during_unload):
        voip_devices.async_get_or_create(registration)
        await hass.config_entries.async_reload(config_entry.entry_id)
    restored = config_entry.runtime_data.domain_data.devices.devices[account.uri]
    assert restored.incoming_only


async def test_registered_phone_outbound_contact(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
) -> None:
    """Registration alone cannot supply an outbound destination, even after reload."""
    account = SipEndpoint("<sip:phone@home-assistant>")
    registration = RegistrationInfo(
        caller_endpoint=account,
        contact_endpoint=SipEndpoint("<sip:phone@registrar>"),
        headers={},
        peer_address=("192.168.1.210", 5060),
        expires=3600,
    )
    voip_devices.async_get_or_create(registration)
    await hass.async_block_till_done()
    call_info.caller_endpoint = account
    call_info.peer_address = registration.peer_address
    call_info.contact_endpoint = SipEndpoint("<sip:phone@192.168.1.210:5064>")
    assert not HassVoipDatagramProtocol(hass, voip_devices).is_valid_call(call_info)
    switch = entity_registry.async_get_entity_id(
        "switch", voip.DOMAIN, f"{account.uri}-allow_call"
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    assert protocol.is_valid_registration(registration)
    device = devices.devices[account.uri]
    satellite = device.protocol
    assert isinstance(satellite, VoipAssistSatellite)
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="Hello",
        media_id=_MEDIA_ID,
        original_media_id=_MEDIA_ID,
        tts_token=None,
        media_id_source="tts",
    )
    assert protocol.is_valid_call(call_info)
    assert device.contact is None
    assert not satellite.supported_features
    assert not intent.async_device_supports_timers(hass, device.device_id)
    for action in (satellite.async_announce, satellite.async_start_conversation):
        with pytest.raises(HomeAssistantError) as err:
            await action(announcement)
        assert err.value.translation_key == "incoming_only"
    config_entry.runtime_data.domain_data.protocol.outgoing_call.assert_not_called()
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(config_entry.entry_id)
    restored = config_entry.runtime_data.domain_data.devices.devices[account.uri]
    assert restored.contact is None
    assert restored.incoming_only


async def test_register_then_call(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    voip_devices: VoIPDevices,
) -> None:
    """Discover a phone by REGISTER and accept its INVITE after approval."""
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    transport = Mock()
    transport.get_extra_info.return_value = ("192.168.1.10", 5060)
    protocol.connection_made(transport)
    peer = ("192.168.1.210", 5062)
    account = "sip:phone@home-assistant"
    contact = "sip:phone@192.168.1.210:5062"

    def send(
        method: str,
        seq: int,
        to: str,
        contact_uri: str,
        body: str = "",
        *,
        extra_header: str = "Expires: 3600",
        source: tuple[str, int] = peer,
    ) -> bytes:
        request = "\r\n".join(
            [
                f"{method} sip:192.168.1.10 SIP/2.0",
                f"Via: SIP/2.0/UDP {peer[0]}:{peer[1]};branch=z9hG4bK{seq}",
                f"From: <{account}>;tag=phone",
                f"To: <{to}>",
                f"Contact: <{contact_uri}>",
                f"Call-ID: {method}@phone",
                f"CSeq: {seq} {method}",
                extra_header,
                f"Content-Length: {len(body)}",
                "",
                body,
            ]
        )
        transport.sendto.reset_mock()
        protocol.datagram_received(request.encode(), source)
        transport.sendto.assert_called_once()
        response, address = transport.sendto.call_args.args
        assert address == source
        return response.split(b"\r\n", 1)[0]

    assert send("REGISTER", 1, account, contact) == b"SIP/2.0 403 Forbidden"
    await hass.async_block_till_done()
    device = voip_devices.devices[account]
    assert device.contact is None
    entry = device_registry.async_get(device.device_id)
    assert entry is not None
    assert entry.name == peer[0]
    assert entry.configuration_url == f"http://{peer[0]}"
    assert device_registry.async_get(device.device_id) is entry
    switch_id = entity_registry.async_get_entity_id(
        "switch", voip.DOMAIN, f"{account}-allow_call"
    )
    assert switch_id is not None
    assert hass.states.is_state(switch_id, STATE_OFF)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    assert send("REGISTER", 3, account, contact) == b"SIP/2.0 200 OK"
    assert (
        send("REGISTER", 2, account, contact, source=("192.168.1.211", 5062))
        == b"SIP/2.0 403 Forbidden"
    )
    other_device = voip_devices.devices[f"via/192.168.1.211/{account}"]
    assert other_device.device_id != device.device_id

    assert device.contact is None

    call_contact = "sip:phone@192.168.1.210:5064"
    offer = (
        "v=0\r\no=phone 1 1 IN IP4 192.168.1.210\r\ns=-\r\n"
        "c=IN IP4 192.168.1.210\r\nt=0 0\r\n"
        "m=audio 5004 RTP/AVP 123\r\na=rtpmap:123 opus/48000/2\r\n"
    )
    # Exercise call authorization and the SIP answer without opening media sockets.
    with (
        patch.object(
            protocol, "_allocate_rtp_sockets", return_value=(Mock(), Mock())
        ) as allocate,
        patch.object(protocol, "_create_rtp_server") as start_media,
    ):
        allocate.return_value[0].getsockname.return_value = ("", 5006)
        assert (
            send(
                "INVITE",
                1,
                "sip:192.168.1.10",
                call_contact,
                offer,
                extra_header="Content-Type: application/sdp",
            )
            == b"SIP/2.0 200 OK"
        )
        await hass.async_block_till_done()
    assert start_media.await_args.args[0] is protocol.valid_protocol_factory
    assert list(voip_devices) == [device, other_device]
    assert (
        device_registry.async_get(device.device_id).configuration_url
        == f"http://{peer[0]}"
    )
    assert device.contact is None
    assert send("REGISTER", 4, account, contact) == b"SIP/2.0 200 OK"
    assert device.contact is None
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch_id}, blocking=True
    )
    assert send("REGISTER", 5, account, contact) == b"SIP/2.0 403 Forbidden"
    assert device.contact is None
    await hass.async_block_till_done()


async def test_calls_not_allowed(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a pre-recorded message is played when calls aren't allowed."""
    protocol: PreRecordMessageProtocol = make_protocol(hass, voip_devices, call_info)
    assert isinstance(protocol, PreRecordMessageProtocol)
    assert protocol.file_name == "problem.pcm"

    # Test the playback
    done = asyncio.Event()
    played_audio_bytes = b""

    def send_audio(audio_bytes: bytes, **kwargs):
        nonlocal played_audio_bytes

        # Should be problem.pcm from components/voip
        played_audio_bytes = audio_bytes
        # Use call_soon_threadsafe because send_audio runs in an executor thread
        hass.loop.call_soon_threadsafe(done.set)

    protocol.transport = Mock()
    protocol.loop_delay = 0
    with patch.object(protocol, "send_audio", send_audio):
        protocol.on_chunk(bytes(_ONE_SECOND))

        async with asyncio.timeout(1):
            await done.wait()

    assert sum(played_audio_bytes) > 0
    assert played_audio_bytes == snapshot


async def test_pipeline_not_found(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a pre-recorded message is played when a pipeline isn't found."""
    with patch(
        "homeassistant.components.voip.voip.async_get_pipeline", return_value=None
    ):
        protocol: PreRecordMessageProtocol = make_protocol(
            hass, voip_devices, call_info
        )

    assert isinstance(protocol, PreRecordMessageProtocol)
    assert protocol.file_name == "problem.pcm"


async def test_satellite_prepared(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
    satellite: VoipAssistSatellite,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that satellite is prepared for a call."""
    pipeline = assist_pipeline.Pipeline(
        conversation_engine="test",
        conversation_language="en",
        language="en",
        name="test",
        stt_engine="test",
        stt_language="en",
        tts_engine="test",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )

    with (
        patch(
            "homeassistant.components.voip.voip.async_get_pipeline",
            return_value=pipeline,
        ),
    ):
        protocol = make_protocol(hass, voip_devices, call_info)
        assert protocol == satellite


@pytest.mark.parametrize(
    ("stt_engine", "tts_engine", "accepted"),
    [
        (None, None, True),
        # The conversation entity does not handle audio when an engine is set
        ("test", None, False),
        (None, "test", False),
    ],
)
async def test_conversation_entity_handles_audio(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
    satellite: VoipAssistSatellite,
    stt_engine: str | None,
    tts_engine: str | None,
    accepted: bool,
) -> None:
    """Test a call with a conversation entity that hears and speaks itself."""
    pipeline = assist_pipeline.Pipeline(
        conversation_engine="conversation.audio_agent",
        conversation_language="en",
        language="en",
        name="test",
        stt_engine=stt_engine,
        stt_language=None,
        tts_engine=tts_engine,
        tts_language=None,
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )

    with (
        patch(
            "homeassistant.components.voip.voip.async_get_pipeline",
            return_value=pipeline,
        ),
        patch(
            "homeassistant.components.voip.voip.conversation.async_get_agent_info",
            return_value=conversation.AgentInfo(
                id="conversation.audio_agent",
                name="Audio Agent",
                supports_streaming=True,
                supports_audio_input=True,
                supports_audio_output=True,
            ),
        ),
    ):
        protocol = make_protocol(hass, voip_devices, call_info)

    assert (protocol == satellite) is accepted
    assert isinstance(protocol, PreRecordMessageProtocol) is not accepted


async def test_pipeline(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
    call_info: CallInfo,
) -> None:
    """Test that pipeline function is called from RTP protocol."""
    voip_user_id = satellite.config_entry.data["user"]
    assert voip_user_id

    # Satellite is muted until a call begins
    assert satellite.state == AssistSatelliteState.IDLE

    done = asyncio.Event()

    # Used to test that audio queue is cleared before pipeline starts
    bad_chunk = bytes([1, 2, 3, 4])

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context: Context,
        *args,
        device_id: str | None,
        tts_audio_output: str | dict[str, Any] | None,
        **kwargs,
    ):
        assert context.user_id == voip_user_id
        assert device_id == voip_device.device_id

        # voip can only stream WAV
        assert tts_audio_output == {
            TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
            TextToSpeechCommonOption.PREFERRED_GAIN: 6,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
        }

        stt_stream = kwargs["stt_stream"]
        event_callback = kwargs["event_callback"]
        in_command = False
        async for chunk in stt_stream:
            # Stream will end when VAD detects end of "speech"
            assert chunk != bad_chunk
            if sum(chunk) > 0:
                in_command = True
            elif in_command:
                break  # done with command

        # Test empty data
        event_callback(
            assist_pipeline.PipelineEvent(
                type="not-used",
                data={},
            )
        )

        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_START,
                data={"engine": "test", "metadata": {}},
            )
        )

        assert satellite.state == AssistSatelliteState.LISTENING

        # Fake STT result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_END,
                data={"stt_output": {"text": "fake-text"}},
            )
        )

        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_START,
                data={
                    "engine": "test",
                    "language": hass.config.language,
                    "intent_input": "fake-text",
                    "conversation_id": None,
                    "device_id": None,
                },
            )
        )

        assert satellite.state == AssistSatelliteState.PROCESSING

        # Fake intent result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_END,
                data={
                    "intent_output": {
                        "conversation_id": "fake-conversation",
                    }
                },
            )
        )

        # Fake tts result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_START,
                data={
                    "engine": "test",
                    "language": hass.config.language,
                    "voice": "test",
                    "tts_input": "fake-text",
                },
            )
        )

        assert satellite.state == AssistSatelliteState.RESPONDING

        # Proceed with media output
        mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.RUN_END
            )
        )

    original_tts_response_finished = satellite.tts_response_finished

    def tts_response_finished():
        original_tts_response_finished()
        done.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch.object(satellite, "tts_response_finished", tts_response_finished),
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())

        assert satellite.state == AssistSatelliteState.IDLE

        # Ensure audio queue is cleared before pipeline starts
        satellite._audio_queue.put_nowait(bad_chunk)

        def send_audio(*args, **kwargs):
            # Don't send audio
            pass

        satellite.send_audio = Mock(side_effect=send_audio)

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # "speech"
        satellite.on_chunk(bytes([255] * _ONE_SECOND * 2))

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for mock pipeline to exhaust the audio stream
        async with asyncio.timeout(1):
            await done.wait()

        # Finished speaking
        assert satellite.state == AssistSatelliteState.IDLE


async def test_stt_stream_timeout(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
) -> None:
    """Test timeout in STT stream during pipeline run."""
    done = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]
        async for _chunk in stt_stream:
            # Iterate over stream
            pass

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        satellite._tones = Tones(0)
        satellite._audio_chunk_timeout = 0.001
        transport = Mock(spec=["close"])
        satellite.connection_made(transport)

        # Closing the transport will cause the test to succeed
        transport.close.side_effect = done.set

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for mock pipeline to time out
        async with asyncio.timeout(1):
            await done.wait()


async def test_tts_timeout(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test that TTS will time out based on its length."""
    done = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]
        event_callback = kwargs["event_callback"]
        in_command = False
        async for chunk in stt_stream:
            if sum(chunk) > 0:
                in_command = True
            elif in_command:
                break  # done with command

        # Fake STT result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_END,
                data={"stt_output": {"text": "fake-text"}},
            )
        )

        # Fake intent result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_END,
                data={
                    "intent_output": {
                        "conversation_id": "fake-conversation",
                    }
                },
            )
        )

        # Proceed with media output
        mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

    tone_bytes = bytes([1, 2, 3, 4])

    async def async_send_audio(audio_bytes: bytes, **kwargs):
        if audio_bytes == tone_bytes:
            # Not TTS
            return

        # Block here to force a timeout in _send_tts
        await asyncio.sleep(2)

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        satellite._tts_extra_timeout = 0.001
        for tone in Tones:
            satellite._tone_bytes[tone] = tone_bytes

        satellite.connection_made(Mock())

        original_send_tts = satellite._send_tts

        async def send_tts(*args, **kwargs):
            # Call original then end test successfully
            with pytest.raises(TimeoutError):
                await original_send_tts(*args, **kwargs)

            done.set()

        satellite._async_send_audio = AsyncMock(side_effect=async_send_audio)  # type: ignore[method-assign]
        satellite._send_tts = AsyncMock(side_effect=send_tts)  # type: ignore[method-assign]

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # "speech"
        satellite.on_chunk(bytes([255] * _ONE_SECOND * 2))

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for mock pipeline to exhaust the audio stream
        async with asyncio.timeout(1):
            await done.wait()


@pytest.mark.usefixtures("silent_tones")
async def test_tts_wrong_extension(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test that TTS will only stream WAV audio."""
    satellite.addr = ("192.168.1.1", 12345)

    done = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]
        event_callback = kwargs["event_callback"]
        in_command = False
        async for chunk in stt_stream:
            if sum(chunk) > 0:
                in_command = True
            elif in_command:
                break  # done with command

        # Fake STT result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_END,
                data={"stt_output": {"text": "fake-text"}},
            )
        )

        # Fake intent result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_END,
                data={
                    "intent_output": {
                        "conversation_id": "fake-conversation",
                    }
                },
            )
        )

        # Proceed with media output
        # Should fail because it's not "wav"
        mock_tts_result_stream = MockResultStream(hass, "mp3", b"")
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        original_send_tts = satellite._send_tts

        async def send_tts(*args, **kwargs):
            # Call original then end test successfully
            with pytest.raises(ValueError):
                await original_send_tts(*args, **kwargs)

            done.set()

        satellite._send_tts = AsyncMock(side_effect=send_tts)  # type: ignore[method-assign]

        satellite.connection_made(Mock())

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # "speech"
        satellite.on_chunk(bytes([255] * _ONE_SECOND * 2))

        # silence (assumes relaxed VAD sensitivity)
        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for mock pipeline to exhaust the audio stream
        async with asyncio.timeout(3):
            await done.wait()


@pytest.mark.usefixtures("silent_tones")
async def test_tts_wrong_wav_format(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test that TTS will only stream WAV audio with a specific format."""
    satellite.addr = ("192.168.1.1", 12345)

    done = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]
        event_callback = kwargs["event_callback"]
        in_command = False
        async for chunk in stt_stream:
            if sum(chunk) > 0:
                in_command = True
            elif in_command:
                break  # done with command

        # Fake STT result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_END,
                data={"stt_output": {"text": "fake-text"}},
            )
        )

        # Fake intent result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_END,
                data={
                    "intent_output": {
                        "conversation_id": "fake-conversation",
                    }
                },
            )
        )

        # Proceed with media output
        # Should fail because it's not 16Khz
        mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav(22050))
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        original_send_tts = satellite._send_tts

        async def send_tts(*args, **kwargs):
            # Call original then end test successfully
            with pytest.raises(ValueError):
                await original_send_tts(*args, **kwargs)

            done.set()

        satellite._send_tts = AsyncMock(side_effect=send_tts)  # type: ignore[method-assign]

        satellite.connection_made(Mock())

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # "speech"
        satellite.on_chunk(bytes([255] * _ONE_SECOND * 2))

        # silence (assumes relaxed VAD sensitivity)
        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for mock pipeline to exhaust the audio stream
        async with asyncio.timeout(3):
            await done.wait()


@pytest.mark.usefixtures("silent_tones")
async def test_empty_tts_output(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test that TTS will not stream when output is empty."""
    satellite.addr = ("192.168.1.1", 12345)

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]
        event_callback = kwargs["event_callback"]
        in_command = False
        async for chunk in stt_stream:
            if sum(chunk) > 0:
                in_command = True
            elif in_command:
                break  # done with command

        # Fake STT result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.STT_END,
                data={"stt_output": {"text": "fake-text"}},
            )
        )

        # Fake intent result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.INTENT_END,
                data={
                    "intent_output": {
                        "conversation_id": "fake-conversation",
                    }
                },
            )
        )

        # Empty TTS output
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {}},
            )
        )

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
        ) as mock_send_tts,
    ):
        satellite.connection_made(Mock())

        # silence
        satellite.on_chunk(bytes(_ONE_SECOND))

        # "speech"
        satellite.on_chunk(bytes([255] * _ONE_SECOND * 2))

        # silence (assumes relaxed VAD sensitivity)
        satellite.on_chunk(bytes(_ONE_SECOND))

        # No more chunks: another chunk would start a second pipeline run, which
        # clears _tts_done again.
        async with asyncio.timeout(2):
            await satellite._tts_done.wait()

        mock_send_tts.assert_not_called()


async def test_run_without_tts(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test that a run without a response does not block the next run."""
    satellite.addr = ("192.168.1.1", 12345)

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        event_callback = kwargs["event_callback"]
        async for _chunk in kwargs["stt_stream"]:
            break

        # A conversation entity that speaks itself gave no response
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.RUN_END
            )
        )

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
        ) as mock_send_tts,
    ):
        satellite.connection_made(Mock())
        satellite.on_chunk(bytes(_ONE_SECOND))

        async with asyncio.timeout(2):
            await satellite._tts_done.wait()

        mock_send_tts.assert_not_called()


async def test_pipeline_error(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a pipeline error causes the error tone to be played."""
    done = asyncio.Event()
    played_audio_bytes = b""

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        # Fake error
        event_callback = kwargs["event_callback"]
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.ERROR,
                data={"code": "error-code", "message": "error message"},
            )
        )

    async def async_send_audio(audio_bytes: bytes, **kwargs):
        nonlocal played_audio_bytes

        # Should be error.pcm from components/voip
        played_audio_bytes = audio_bytes
        done.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
    ):
        satellite._tones = Tones.ERROR
        satellite.connection_made(Mock())
        satellite._async_send_audio = AsyncMock(side_effect=async_send_audio)  # type: ignore[method-assign]

        satellite.on_chunk(bytes(_ONE_SECOND))

        # Wait for error tone to be played
        async with asyncio.timeout(1):
            await done.wait()

        assert sum(played_audio_bytes) > 0
        assert played_audio_bytes == snapshot


async def test_hangup_during_listening_tone(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test a hang-up during the listening tone doesn't block the next call."""
    pipeline_started = asyncio.Event()
    tone_playing = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        pipeline_started.set()

    async def async_send_audio_forever(*args, **kwargs):
        tone_playing.set()
        await asyncio.Event().wait()

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        satellite._tones = Tones.LISTENING
        satellite._async_send_audio = AsyncMock(side_effect=async_send_audio_forever)  # type: ignore[method-assign]

        # First call hangs up while the listening tone is still playing,
        # before the pipeline task reaches its try/finally block
        satellite.connection_made(Mock())
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(1):
            await tone_playing.wait()

        first_task = satellite._run_pipeline_task
        assert first_task is not None

        satellite.disconnect()
        with pytest.raises(asyncio.CancelledError):
            await first_task

        assert satellite._run_pipeline_task is None
        assert not pipeline_started.is_set()

        # The next call must still start a pipeline
        satellite._async_send_audio = AsyncMock()  # type: ignore[method-assign]
        satellite.connection_made(Mock())
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(1):
            await pipeline_started.wait()


async def test_cancelled_pipeline_keeps_next_call_pipeline(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
) -> None:
    """Test a cancelled pipeline's cleanup doesn't clear the next call's pipeline."""
    pipeline_runs = 0
    first_pipeline_running = asyncio.Event()
    second_pipeline_running = asyncio.Event()
    second_pipeline_received_audio = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        nonlocal pipeline_runs
        pipeline_runs += 1
        run_number = pipeline_runs

        stt_stream = kwargs["stt_stream"]

        if run_number == 1:
            first_pipeline_running.set()
        if run_number == 2:
            second_pipeline_running.set()

        async for chunk in stt_stream:
            if run_number == 2 and chunk:
                second_pipeline_received_audio.set()

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        satellite._tones = Tones(0)

        # First call hangs up while its pipeline is running
        satellite.connection_made(Mock())
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(1):
            await first_pipeline_running.wait()

        first_task = satellite._run_pipeline_task
        assert first_task is not None
        satellite.disconnect()

        # Next call starts before the first pipeline has run its cleanup
        satellite.connection_made(Mock())
        satellite.on_chunk(bytes(_ONE_SECOND))
        second_task = satellite._run_pipeline_task
        assert second_task is not None
        assert second_task is not first_task

        try:
            with contextlib.suppress(asyncio.CancelledError):
                await first_task

            # The first pipeline's cleanup must not clear the second's
            # reference, or disconnect() can no longer cancel it
            assert satellite._run_pipeline_task is second_task

            async with asyncio.timeout(1):
                await second_pipeline_running.wait()

            # More audio on the same call must not start another pipeline
            second_pipeline_received_audio.clear()
            satellite.on_chunk(bytes(_ONE_SECOND))

            async with asyncio.timeout(1):
                await second_pipeline_received_audio.wait()

            assert pipeline_runs == 2
        finally:
            second_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await second_task


@pytest.mark.usefixtures("socket_enabled")
async def test_announce(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
    call_info: CallInfo,
) -> None:
    """A phone that already has a call route keeps using it after registration."""
    saved_contact = SipEndpoint("<sip:phone@192.168.1.210:5064>")
    call_info.contact_endpoint = saved_contact
    assert voip_devices.async_get_or_create(call_info) is voip_device
    registration = RegistrationInfo(
        call_info.caller_endpoint,
        SipEndpoint("<sip:phone@registrar>"),
        {},
        (call_info.caller_endpoint.host, 5060),
        3600,
    )
    assert voip_devices.async_get_or_create(registration) is voip_device
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
    )

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "assist_satellite",
            "announce",
            service_data={"media_id": "http://example.com"},
            blocking=True,
            target={
                "entity_id": satellite.entity_id,
            },
        )
    assert err.value.translation_domain == "voip"
    assert err.value.translation_key == "non_tts_announcement"

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but "outgoing_call" is not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()

    with (
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
        ) as mock_send_tts,
    ):
        announce_task = hass.async_create_background_task(
            satellite.async_announce(announcement), "voip_announce"
        )
        await asyncio.sleep(0)
        satellite.connection_made(Mock())
        mock_protocol.outgoing_call.assert_called_once()
        assert mock_protocol.outgoing_call.call_args.kwargs["contact"] == saved_contact

        # Trigger announcement
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(2):
            await announce_task

        mock_send_tts.assert_called_once_with(
            mock_tts_result_stream, wait_for_tone=False
        )


@pytest.mark.usefixtures("socket_enabled")
async def test_voip_id_is_ip_address(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
) -> None:
    """Test announcement when VoIP is an IP address instead of a SIP header."""
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
    )

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but "outgoing_call" is not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()

    with (
        patch.object(voip_device, "voip_id", "192.168.68.10"),
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
        ) as mock_send_tts,
    ):
        announce_task = hass.async_create_background_task(
            satellite.async_announce(announcement), "voip_announce"
        )
        await asyncio.sleep(0)
        satellite.connection_made(Mock())
        mock_protocol.outgoing_call.assert_called_once()
        assert (
            mock_protocol.outgoing_call.call_args.kwargs["destination"].host
            == "192.168.68.10"
        )

        # Trigger announcement
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(2):
            await announce_task

        mock_send_tts.assert_called_once_with(
            mock_tts_result_stream, wait_for_tone=False
        )


@pytest.mark.usefixtures("socket_enabled")
async def test_announce_timeout(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    satellite: VoipAssistSatellite,
) -> None:
    """Test announcement when user does not pick up the phone in time."""
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
    )

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but some methods are not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()
    mock_protocol.cancel_call = Mock()

    # Very short timeout which will trigger because we don't send any audio in
    with (
        patch(
            "homeassistant.components.voip.assist_satellite._ANNOUNCEMENT_RING_TIMEOUT",
            0.01,
        ),
    ):
        satellite.connection_made(Mock())
        with pytest.raises(TimeoutError):
            await satellite.async_announce(announcement)


@pytest.mark.usefixtures("socket_enabled")
async def test_announce_cancelled(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    satellite: VoipAssistSatellite,
) -> None:
    """Test cancelling an announcement cancels the SIP call and cleans up."""
    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    call_info = Mock()
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock(return_value=call_info)
    mock_protocol.cancel_call = Mock()

    announce_task = hass.async_create_background_task(
        satellite.async_announce(announcement), "voip_announce"
    )
    await asyncio.sleep(0)
    mock_protocol.outgoing_call.assert_called_once()

    announce_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await announce_task

    mock_protocol.cancel_call.assert_called_once_with(call_info)
    assert satellite._check_announcement_pickup_task is None
    assert satellite._announcement is None


@pytest.mark.usefixtures("socket_enabled")
async def test_announce_disconnect(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
) -> None:
    """Test announcement."""
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
    )

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but "outgoing_call" is not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()

    tts_sent = asyncio.Event()

    with (
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
            side_effect=lambda *args, **kwargs: tts_sent.set(),
        ) as mock_send_tts,
    ):
        announce_task = hass.async_create_background_task(
            satellite.async_announce(announcement), "voip_announce"
        )
        await asyncio.sleep(0)
        satellite.connection_made(Mock())
        mock_protocol.outgoing_call.assert_called_once()

        # Trigger announcement
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(2):
            await tts_sent.wait()

        assert satellite._announcement is announcement
        assert voip_device.is_active

        # Disconnect before the hangup checker gets a chance to disconnect.
        satellite.disconnect()

        assert satellite._announcement is None
        assert not voip_device.is_active

        async with asyncio.timeout(2):
            await announce_task

        mock_send_tts.assert_called_once_with(
            mock_tts_result_stream, wait_for_tone=False
        )


@pytest.mark.usefixtures("socket_enabled")
async def test_announce_disconnect_before_pickup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
) -> None:
    """Test announcement disconnected before pickup."""
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
    )

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but "outgoing_call" is not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()

    announce_task = hass.async_create_background_task(
        satellite.async_announce(announcement), "voip_announce"
    )
    await asyncio.sleep(0)
    satellite.connection_made(Mock())
    mock_protocol.outgoing_call.assert_called_once()

    # No audio has been received, so the pickup checker should still
    # be waiting for the caller to answer.
    assert satellite._last_chunk_time is None
    assert satellite._check_announcement_pickup_task is not None
    assert not satellite._check_announcement_pickup_task.done()

    # Disconnect before the pickup checker detects a timeout.
    satellite.disconnect()

    assert satellite._check_announcement_pickup_task is None
    assert satellite._announcement is None

    async with asyncio.timeout(2):
        await announce_task


@pytest.mark.usefixtures("socket_enabled")
async def test_start_conversation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    satellite: VoipAssistSatellite,
) -> None:
    """Test start conversation."""
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.START_CONVERSATION
    )

    mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token=mock_tts_result_stream.token,
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Protocol has already been mocked, but "outgoing_call" is not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()

    tts_sent = asyncio.Event()

    async def _send_tts(*args, **kwargs):
        tts_sent.set()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context: Context,
        *args,
        device_id: str | None,
        tts_audio_output: str | dict[str, Any] | None,
        **kwargs,
    ):
        event_callback = kwargs["event_callback"]

        # Fake tts result
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_START,
                data={
                    "engine": "test",
                    "language": hass.config.language,
                    "voice": "test",
                    "tts_input": "fake-text",
                },
            )
        )

        # Proceed with media output
        mock_tts_result_stream = MockResultStream(hass, "wav", _empty_wav())
        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.TTS_END,
                data={"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

        event_callback(
            assist_pipeline.PipelineEvent(
                type=assist_pipeline.PipelineEventType.RUN_END
            )
        )

    with (
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._send_tts",
            new=_send_tts,
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
    ):
        satellite.connection_made(Mock())
        conversation_task = hass.async_create_background_task(
            satellite.async_start_conversation(announcement), "voip_start_conversation"
        )
        await asyncio.sleep(0)
        mock_protocol.outgoing_call.assert_called_once()

        # Trigger announcement and wait for it to finish
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(2):
            await tts_sent.wait()

        # Trigger pipeline
        satellite.on_chunk(bytes(_ONE_SECOND))
        satellite.on_chunk(bytes(_ONE_SECOND))
        async with asyncio.timeout(3):
            # Wait for Conversation end
            await conversation_task


@pytest.mark.usefixtures("socket_enabled")
async def test_start_conversation_user_doesnt_pick_up(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    satellite: VoipAssistSatellite,
) -> None:
    """Test start conversation when the user doesn't pick up."""
    satellite.addr = ("192.168.1.1", 12345)
    assert (
        satellite.supported_features
        & assist_satellite.AssistSatelliteEntityFeature.START_CONVERSATION
    )

    # Protocol has already been mocked, but "outgoing_call" and
    # "cancel_call" are not async
    mock_protocol: AsyncMock = config_entry.runtime_data.domain_data.protocol
    mock_protocol.outgoing_call = Mock()
    mock_protocol.cancel_call = Mock()

    announcement = assist_satellite.AssistSatelliteAnnouncement(
        message="test announcement",
        media_id=_MEDIA_ID,
        tts_token="test-token",
        original_media_id=_MEDIA_ID,
        media_id_source="tts",
    )

    # Very short timeout which will trigger because we don't send any audio in
    with (
        patch(
            "homeassistant.components.voip.assist_satellite._ANNOUNCEMENT_RING_TIMEOUT",
            0.1,
        ),
    ):
        satellite.connection_made(Mock())

        with pytest.raises(TimeoutError):
            await satellite.async_start_conversation(announcement)
