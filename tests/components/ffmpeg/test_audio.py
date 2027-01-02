"""Test audio conversion with FFmpeg."""

from collections.abc import AsyncGenerator
import io
import math
from pathlib import Path
import struct
from unittest.mock import AsyncMock, MagicMock, patch
import wave

import pytest

from homeassistant.components import ffmpeg
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component


async def test_async_convert_audio_error(hass: HomeAssistant) -> None:
    """Test that ffmpeg failing during audio conversion will raise an error."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    async def bad_data_gen():
        yield bytes(0)

    with pytest.raises(HomeAssistantError):
        # Simulate a bad WAV file
        async for _chunk in ffmpeg.async_convert_audio(
            hass, "wav", bad_data_gen(), "mp3"
        ):
            pass


def _streaming_wav_header(
    sample_rate: int = 22050,
    sample_width: int = 2,
    sample_channels: int = 1,
) -> bytes:
    """Create a WAV header like a streaming TTS source does, with no frames."""
    with io.BytesIO() as wav_io:
        wav_writer: wave.Wave_write = wave.open(wav_io, "wb")
        with wav_writer:
            wav_writer.setframerate(sample_rate)
            wav_writer.setsampwidth(sample_width)
            wav_writer.setnchannels(sample_channels)

        return wav_io.getvalue()


async def _async_chunks(*chunks: bytes) -> AsyncGenerator[bytes]:
    """Yield audio chunks."""
    for chunk in chunks:
        yield chunk


@pytest.mark.parametrize(
    ("chunks", "expected_input_args", "expected_stdin"),
    [
        pytest.param(
            [_streaming_wav_header(), b"chunk1", b"chunk2"],
            ["-f", "s16le", "-ar", "22050", "-ac", "1", "-probesize", "32"],
            b"chunk1chunk2",
            id="header_in_first_chunk",
        ),
        pytest.param(
            [_streaming_wav_header()[:20], _streaming_wav_header()[20:] + b"chunk1"],
            ["-f", "s16le", "-ar", "22050", "-ac", "1", "-probesize", "32"],
            b"chunk1",
            id="header_split_across_chunks",
        ),
        pytest.param(
            [
                _streaming_wav_header(
                    sample_rate=48000, sample_channels=2, sample_width=4
                )
            ],
            ["-f", "s32le", "-ar", "48000", "-ac", "2", "-probesize", "32"],
            b"",
            id="header_48khz_stereo_32bit",
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_is_unwrapped(
    hass: HomeAssistant,
    chunks: list[bytes],
    expected_input_args: list[str],
    expected_stdin: bytes,
) -> None:
    """Test that a streaming WAV source is fed to ffmpeg as raw samples."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass, "wav", _async_chunks(*chunks), "flac"
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    assert command[4 : command.index("-i")] == expected_input_args

    written = b"".join(call.args[0] for call in mock_process.stdin.write.call_args_list)
    assert written == expected_stdin


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([b"NOTRIFF" + bytes(64)], id="not_a_wav_file"),
        pytest.param([b""], id="empty"),
        # A known data size means other chunks may follow the audio
        pytest.param(
            [_streaming_wav_header()[:40] + (100).to_bytes(4, "little"), bytes(100)],
            id="complete_wav_file",
        ),
        # 3 == WAVE_FORMAT_IEEE_FLOAT
        pytest.param(
            [
                _streaming_wav_header()[:20]
                + (3).to_bytes(2, "little")
                + _streaming_wav_header()[22:]
            ],
            id="not_pcm",
        ),
    ],
)
async def test_async_convert_audio_wav_fallback(
    hass: HomeAssistant, chunks: list[bytes]
) -> None:
    """Test that audio which cannot be unwrapped is passed to ffmpeg as a WAV file."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass, "wav", _async_chunks(*chunks), "flac"
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    assert command[4 : command.index("-i")] == ["-f", "wav", "-probesize", "32"]

    written = b"".join(call.args[0] for call in mock_process.stdin.write.call_args_list)
    assert written == b"".join(chunks)


async def test_async_convert_audio_streaming_wav_roundtrip(hass: HomeAssistant) -> None:
    """Test that unwrapped audio is converted correctly by ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    # 0.1 seconds of silence at 22050 Hz
    audio = bytes(2 * 2205)

    converted = b"".join(
        [
            chunk
            async for chunk in ffmpeg.async_convert_audio(
                hass,
                "wav",
                _async_chunks(_streaming_wav_header(), audio),
                "wav",
                to_sample_rate=16000,
                to_sample_channels=1,
                to_sample_bytes=2,
            )
        ]
    )

    with (
        io.BytesIO(converted) as converted_io,
        wave.open(converted_io, "rb") as wav_file,
    ):
        assert wav_file.getframerate() == 16000
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2

    # ffmpeg cannot rewind a pipe to fill in the size, so measure the audio that
    # follows the 44 byte header. 0.1 seconds at 16Khz is 1600 16-bit samples.
    assert (len(converted) - 44) == pytest.approx(1600 * 2, abs=200)


@pytest.mark.parametrize(
    ("sample_channels", "to_sample_rate", "to_sample_channels", "expected_header"),
    [
        # Headers as written by ffmpeg to a pipe
        pytest.param(
            1,
            22050,
            1,
            b"RIFF\xff\xff\xff\xffWAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
            b"\x22\x56\x00\x00\x44\xac\x00\x00\x02\x00\x10\x00"
            b"data\xff\xff\xff\xff",
            id="mono",
        ),
        pytest.param(
            2,
            None,
            None,
            b"RIFF\xff\xff\xff\xffWAVEfmt \x10\x00\x00\x00\x01\x00\x02\x00"
            b"\x22\x56\x00\x00\x88\x58\x01\x00\x04\x00\x10\x00"
            b"data\xff\xff\xff\xff",
            id="stereo_any_rate",
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_passthrough(
    hass: HomeAssistant,
    sample_channels: int,
    to_sample_rate: int | None,
    to_sample_channels: int | None,
    expected_header: bytes,
) -> None:
    """Test that WAV audio already in the requested format skips ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    with patch("asyncio.create_subprocess_exec") as mock_create_subprocess_exec:
        converted = b"".join(
            [
                chunk
                async for chunk in ffmpeg.async_convert_audio(
                    hass,
                    "wav",
                    _async_chunks(
                        _streaming_wav_header(sample_channels=sample_channels)
                        + b"chunk1",
                        b"chunk2",
                    ),
                    "wav",
                    to_sample_rate=to_sample_rate,
                    to_sample_channels=to_sample_channels,
                    to_sample_bytes=2,
                )
            ]
        )

    mock_create_subprocess_exec.assert_not_called()
    assert converted == expected_header + b"chunk1chunk2"


@pytest.mark.parametrize(
    ("header", "to_extension", "to_sample_rate", "to_sample_channels"),
    [
        pytest.param(_streaming_wav_header(), "flac", 22050, 1, id="other_format"),
        pytest.param(_streaming_wav_header(), "wav", 16000, 1, id="other_rate"),
        pytest.param(_streaming_wav_header(), "wav", 22050, 2, id="other_channels"),
        pytest.param(
            _streaming_wav_header(sample_width=4), "wav", 22050, 1, id="32bit"
        ),
        # ffmpeg writes a different header for more than 2 channels
        pytest.param(
            _streaming_wav_header(sample_channels=3), "wav", 22050, 3, id="3_channels"
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_needs_ffmpeg(
    hass: HomeAssistant,
    header: bytes,
    to_extension: str,
    to_sample_rate: int,
    to_sample_channels: int,
) -> None:
    """Test that WAV audio in a different format is converted by ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass,
            "wav",
            _async_chunks(header, b"chunk1"),
            to_extension,
            to_sample_rate=to_sample_rate,
            to_sample_channels=to_sample_channels,
            to_sample_bytes=2,
        ):
            pass

    mock_create_subprocess_exec.assert_called_once()


@pytest.mark.parametrize(
    ("to_extension", "to_sample_rate", "expected_filters"),
    [
        pytest.param(
            "flac",
            48000,
            "aresample=48000,volume=6dB,alimiter=level=false:latency=true",
            id="output_rate",
        ),
        # WAV in the format of the source is not passed through with a gain
        pytest.param(
            "wav",
            None,
            "volume=6dB,alimiter=level=false:latency=true",
            id="source_rate",
        ),
    ],
)
async def test_async_convert_audio_gain(
    hass: HomeAssistant,
    to_extension: str,
    to_sample_rate: int | None,
    expected_filters: str,
) -> None:
    """Test that a gain adds the gain and limiter filters to the command."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass,
            "wav",
            _async_chunks(_streaming_wav_header(), b"chunk1"),
            to_extension,
            to_sample_rate=to_sample_rate,
            to_sample_bytes=2,
            gain_db=6,
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    assert command[command.index("-af") + 1] == expected_filters
    # The filters are an output option
    assert command.index("-af") > command.index("-i")


@pytest.mark.parametrize(
    ("amplitude", "expected_peak"),
    [
        # Quiet audio gets the full gain of 6 dB
        pytest.param(1000, pytest.approx(1995, abs=10), id="quiet"),
        # Loud audio is held at full scale
        pytest.param(30000, pytest.approx(32767, abs=1), id="loud"),
    ],
)
async def test_async_convert_audio_gain_roundtrip(
    hass: HomeAssistant, amplitude: int, expected_peak: int
) -> None:
    """Test that ffmpeg applies the gain, limits loud audio and keeps the length."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    # 0.5 seconds of a 441 Hz sine wave at 22050 Hz, without silence around it
    samples = [
        round(amplitude * math.sin(2 * math.pi * 441 * index / 22050))
        for index in range(11025)
    ]
    audio = struct.pack(f"<{len(samples)}h", *samples)

    converted = b"".join(
        [
            chunk
            async for chunk in ffmpeg.async_convert_audio(
                hass,
                "wav",
                _async_chunks(_streaming_wav_header(), audio),
                "wav",
                to_sample_rate=22050,
                to_sample_channels=1,
                to_sample_bytes=2,
                gain_db=6,
            )
        ]
    )

    # ffmpeg cannot rewind a pipe to fill in the size, so read the audio that
    # follows the header
    data = converted[converted.index(b"data") + 8 :]
    output = struct.unpack(f"<{len(data) // 2}h", data)

    # The limiter does not delay the audio or drop its end
    assert len(output) == len(samples)
    assert max(abs(sample) for sample in output[:50]) > amplitude / 2
    assert max(abs(sample) for sample in output[-50:]) > amplitude / 2
    assert max(abs(sample) for sample in output) == expected_peak


async def _audio_data_gen() -> AsyncGenerator[bytes]:
    """Yield test audio data."""
    yield b"audio"


@pytest.mark.parametrize(
    ("from_extension", "audio_input", "expected_input"),
    [
        pytest.param(
            "wav",
            _audio_data_gen(),
            ["-f", "wav", "-probesize", "32", "-i", "pipe:0"],
            id="streaming_wav",
        ),
        pytest.param(
            "wav",
            Path("input.wav"),
            ["-f", "wav", "-i", "input.wav"],
            id="static_wav",
        ),
        pytest.param(
            "mp3",
            _audio_data_gen(),
            ["-f", "mp3", "-i", "pipe:0"],
            id="streaming_mp3",
        ),
    ],
)
async def test_async_convert_audio_probe_size(
    hass: HomeAssistant,
    from_extension: str,
    audio_input: AsyncGenerator[bytes] | Path,
    expected_input: list[str],
) -> None:
    """Test probe size is limited for streaming WAV conversion only."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass,
            from_extension,
            audio_input,
            "flac",
            to_sample_rate=48000,
            to_sample_channels=1,
            to_sample_bytes=2,
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    input_index = command.index("-i")
    # FFmpeg input options are positional.
    assert command[4 : input_index + 2] == expected_input
    assert command[input_index + 2 :] == [
        "-f",
        "flac",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-sample_fmt",
        "s16",
        "-fflags",
        "+bitexact",
        "pipe:1",
    ]


@pytest.mark.parametrize(
    ("to_bitrate", "expected_encoder_args"),
    [
        pytest.param(None, ["-q:a", "0"], id="default_vbr"),
        pytest.param(48, ["-b:a", "48k"], id="cbr_48k"),
    ],
)
async def test_async_convert_audio_mp3_bitrate(
    hass: HomeAssistant,
    to_bitrate: int | None,
    expected_encoder_args: list[str],
) -> None:
    """Test that a preferred bitrate produces a constant bitrate MP3."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in ffmpeg.async_convert_audio(
            hass,
            "wav",
            _audio_data_gen(),
            "mp3",
            to_sample_rate=24000,
            to_sample_channels=1,
            to_bitrate=to_bitrate,
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    input_index = command.index("-i")
    assert command[input_index + 2 :] == [
        "-f",
        "mp3",
        "-ar",
        "24000",
        "-ac",
        "1",
        *expected_encoder_args,
        "-fflags",
        "+bitexact",
        "pipe:1",
    ]


@pytest.mark.parametrize(
    ("sample_rate", "sample_width", "channels"),
    [
        pytest.param(16000, 5, 1, id="sample_width"),
        pytest.param(0, 2, 1, id="sample_rate"),
        pytest.param(16000, 2, 0, id="channels"),
    ],
)
def test_pcm_format_invalid(sample_rate: int, sample_width: int, channels: int) -> None:
    """Test a PCM format that cannot be converted is rejected."""
    with pytest.raises(ValueError):
        ffmpeg.PcmFormat(
            sample_rate=sample_rate, sample_width=sample_width, channels=channels
        )


async def test_async_convert_audio_ffmpeg_not_set_up(hass: HomeAssistant) -> None:
    """Test that conversion needs the ffmpeg integration."""
    with pytest.raises(ValueError, match="ffmpeg component not initialized"):
        async for _chunk in ffmpeg.async_convert_audio(
            hass, "wav", _async_chunks(b"audio"), "mp3"
        ):
            pass
