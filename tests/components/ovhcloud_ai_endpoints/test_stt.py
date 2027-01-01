"""Tests for the OVHcloud AI Endpoints speech-to-text entity."""

from http import HTTPStatus
import io
from unittest.mock import ANY, AsyncMock
import wave

import httpx2
from openai import APIConnectionError, NotFoundError, Omit, OpenAIError, omit
from openai.types.audio import Transcription
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import CONF_MODEL, CONF_PROMPT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "stt.whisper_large_v3_turbo"
STT_URL = f"/api/stt/{ENTITY_ID}"
SPEECH_CONTENT = (
    "format=wav; codec=pcm; sample_rate=16000; bit_rate=16; channel=1; language=fr-FR"
)
# A whole number of frames for every supported sample width and channel count
AUDIO = bytes(range(6)) * 1024


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity registry snapshot for speech-to-text entities."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_stt_config_entry.entry_id
    )


async def test_supported_metadata(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the languages and audio formats the entity supports."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    client = await hass_client()

    response = await client.get(STT_URL)

    assert response.status == HTTPStatus.OK
    assert await response.json() == snapshot


@pytest.mark.parametrize(
    ("stt_subentry_data", "prompt"),
    [
        pytest.param({CONF_MODEL: "whisper-large-v3-turbo"}, omit, id="no_prompt"),
        pytest.param(
            {
                CONF_MODEL: "whisper-large-v3-turbo",
                CONF_PROMPT: "Cuisine, salon, garage.",
            },
            "Cuisine, salon, garage.",
            id="prompt",
        ),
    ],
)
async def test_transcription(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    prompt: str | Omit,
) -> None:
    """Test transcribing speech with the model and prompt of the subentry."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    client = await hass_client()

    response = await client.post(
        STT_URL, headers={"X-Speech-Content": SPEECH_CONTENT}, data=AUDIO
    )

    assert response.status == HTTPStatus.OK
    assert await response.json() == {
        "text": "Allume la lumière de la cuisine.",
        "result": "success",
    }
    mock_openai_client.audio.transcriptions.create.assert_awaited_once_with(
        model="whisper-large-v3-turbo",
        file=("audio.wav", ANY, "audio/wav"),
        language="fr",
        prompt=prompt,
        response_format="json",
    )


@pytest.mark.parametrize(
    ("speech_content", "language", "channels", "sample_width", "frame_rate"),
    [
        pytest.param(SPEECH_CONTENT, "fr", 1, 2, 16000, id="assist_pipeline"),
        pytest.param(
            "format=wav; codec=pcm; sample_rate=48000; bit_rate=24; channel=2;"
            " language=no-NO",
            "no",
            2,
            3,
            48000,
            id="48khz_24bit_stereo",
        ),
        pytest.param(
            "format=wav; codec=pcm; sample_rate=8000; bit_rate=32; channel=1;"
            " language=zh-CN",
            "zh",
            1,
            4,
            8000,
            id="8khz_32bit_mono",
        ),
        pytest.param(
            "format=wav; codec=pcm; sample_rate=16000; bit_rate=16; channel=1;"
            " language=fil-PH",
            "tl",
            1,
            2,
            16000,
            id="filipino_sent_as_tagalog",
        ),
    ],
)
async def test_audio_sent_as_wav(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    speech_content: str,
    language: str,
    channels: int,
    sample_width: int,
    frame_rate: int,
) -> None:
    """Test the PCM audio is sent in a WAV container, with its language code."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    client = await hass_client()

    response = await client.post(
        STT_URL, headers={"X-Speech-Content": speech_content}, data=AUDIO
    )

    assert response.status == HTTPStatus.OK
    call = mock_openai_client.audio.transcriptions.create.call_args.kwargs
    assert call["language"] == language
    with wave.open(io.BytesIO(call["file"][1]), "rb") as wav_file:
        assert wav_file.getnchannels() == channels
        assert wav_file.getsampwidth() == sample_width
        assert wav_file.getframerate() == frame_rate
        assert wav_file.readframes(wav_file.getnframes()) == AUDIO


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            APIConnectionError(request=httpx2.Request("POST", "https://example.com")),
            id="connection_error",
        ),
        pytest.param(
            NotFoundError(
                message="model not found",
                response=httpx2.Response(
                    status_code=404,
                    request=httpx2.Request(method="POST", url="https://example.com"),
                ),
                body=None,
            ),
            id="unknown_model",
        ),
    ],
)
async def test_transcription_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    error: OpenAIError,
) -> None:
    """Test an API error gives an error result."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    mock_openai_client.audio.transcriptions.create.side_effect = error
    client = await hass_client()

    response = await client.post(
        STT_URL, headers={"X-Speech-Content": SPEECH_CONTENT}, data=AUDIO
    )

    assert response.status == HTTPStatus.OK
    assert await response.json() == {"text": None, "result": "error"}
    assert f"Error during speech-to-text: {error}" in caplog.text


@pytest.mark.parametrize(
    "transcription",
    [
        pytest.param(Transcription(text=""), id="empty"),
        pytest.param(Transcription(text=" "), id="blank"),
        # The client builds responses without validating them
        pytest.param(Transcription.model_construct(text=None), id="null"),
    ],
)
async def test_empty_transcription(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
    transcription: Transcription,
) -> None:
    """Test a transcription without text gives an empty successful result."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    mock_openai_client.audio.transcriptions.create.return_value = transcription
    client = await hass_client()

    response = await client.post(
        STT_URL, headers={"X-Speech-Content": SPEECH_CONTENT}, data=AUDIO
    )

    assert response.status == HTTPStatus.OK
    assert await response.json() == {"text": "", "result": "success"}


async def test_empty_audio(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    mock_stt_config_entry: MockConfigEntry,
) -> None:
    """Test a request without audio gives an error result without calling the API."""
    await setup_integration(hass, mock_stt_config_entry, mock_openai_client)
    client = await hass_client()

    response = await client.post(
        STT_URL, headers={"X-Speech-Content": SPEECH_CONTENT}, data=b""
    )

    assert response.status == HTTPStatus.OK
    assert await response.json() == {"text": None, "result": "error"}
    mock_openai_client.audio.transcriptions.create.assert_not_awaited()
