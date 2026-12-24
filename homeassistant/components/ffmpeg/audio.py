"""Convert audio with FFmpeg."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
import logging
from pathlib import Path
import struct
from typing import TYPE_CHECKING, Final

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

_LOGGER = logging.getLogger(__name__)

# Streaming WAV sources write a header before the sample rate and length of the
# audio are known, so the data chunk size is left as a placeholder.
_WAV_STREAMING_DATA_SIZES: Final[set[int]] = {0, 0xFFFFFFFF}
_WAV_FORMAT_PCM: Final = 1
_WAV_HEADER_MAX_BYTES: Final = 4096
# Sample width in bytes to ffmpeg sample format
_PCM_FFMPEG_FORMATS: Final[dict[int, str]] = {
    1: "u8",  # 8-bit PCM samples are unsigned, like in WAV
    2: "s16le",
    3: "s24le",
    4: "s32le",
}

_CHUNK_SIZE: Final = 4096


@dataclass(frozen=True, slots=True)
class PcmFormat:
    """Format of raw little-endian PCM audio."""

    sample_rate: int
    sample_width: int
    """Bytes per sample. 8-bit samples are unsigned, wider samples are signed."""

    channels: int

    def __post_init__(self) -> None:
        """Verify the format can be converted."""
        if self.sample_width not in _PCM_FFMPEG_FORMATS:
            raise ValueError(f"Unsupported sample width: {self.sample_width}")
        if self.sample_rate <= 0:
            raise ValueError(f"Invalid sample rate: {self.sample_rate}")
        if self.channels <= 0:
            raise ValueError(f"Invalid number of channels: {self.channels}")

    @property
    def ffmpeg_format(self) -> str:
        """Return the ffmpeg sample format."""
        return _PCM_FFMPEG_FORMATS[self.sample_width]


class _IncompleteWavHeader(Exception):
    """Error to indicate more data is needed to parse a WAV header."""


@dataclass(frozen=True)
class _StreamingPcmInfo:
    """Sample format of a streaming WAV source."""

    pcm_format: PcmFormat

    # Audio that was read past the end of the WAV header.
    leftover: bytes


def _parse_streaming_wav_header(header: bytes) -> _StreamingPcmInfo | None:
    """Parse the header of a streaming WAV source.

    Returns None if the audio cannot be fed to ffmpeg as raw samples, and raises
    _IncompleteWavHeader if more data is needed to decide.
    """
    if len(header) < 12:
        raise _IncompleteWavHeader
    if header[0:4] != b"RIFF" or header[8:12] != b"WAVE":
        return None

    bits_per_sample: int | None = None
    sample_rate = 0
    sample_channels = 0
    pos = 12

    while True:
        if len(header) < pos + 8:
            raise _IncompleteWavHeader

        chunk_id = header[pos : pos + 4]
        (chunk_size,) = struct.unpack_from("<I", header, pos + 4)
        chunk_start = pos + 8

        if chunk_id == b"data":
            # A known size means chunks may follow the audio, which would be fed
            # to ffmpeg as if they were samples.
            if bits_per_sample is None or chunk_size not in _WAV_STREAMING_DATA_SIZES:
                return None
            if (
                bits_per_sample % 8
                or (bits_per_sample // 8) not in _PCM_FFMPEG_FORMATS
                or not (sample_rate and sample_channels)
            ):
                return None
            return _StreamingPcmInfo(
                pcm_format=PcmFormat(
                    sample_rate=sample_rate,
                    sample_width=bits_per_sample // 8,
                    channels=sample_channels,
                ),
                leftover=header[chunk_start:],
            )

        if len(header) < chunk_start + chunk_size:
            raise _IncompleteWavHeader

        if chunk_id == b"fmt ":
            if chunk_size < 16:
                return None
            format_tag, sample_channels, sample_rate, _byte_rate, _align, bits = (
                struct.unpack_from("<HHIIHH", header, chunk_start)
            )
            if format_tag != _WAV_FORMAT_PCM:
                return None
            bits_per_sample = bits

        # Chunks are word aligned.
        pos = chunk_start + chunk_size + (chunk_size % 2)


async def _async_read_streaming_wav_header(
    audio_input: AsyncGenerator[bytes],
) -> tuple[_StreamingPcmInfo | None, bytes]:
    """Read a streaming WAV header from a generator.

    Returns the sample format, if usable, and everything read from the generator.
    """
    buffer = b""
    async for chunk in audio_input:
        buffer += chunk
        try:
            if (pcm_info := _parse_streaming_wav_header(buffer)) is not None:
                return pcm_info, buffer
        except _IncompleteWavHeader:
            if len(buffer) <= _WAV_HEADER_MAX_BYTES:
                continue
        return None, buffer

    return None, buffer


async def _async_prepend_audio(
    prefix: bytes, audio_input: AsyncGenerator[bytes]
) -> AsyncGenerator[bytes]:
    """Yield already read audio before the rest of a generator."""
    if prefix:
        yield prefix
    async for chunk in audio_input:
        yield chunk


def audio_gain_filters(gain_db: float, sample_rate: int | None) -> str:
    """Return the ffmpeg filters for a gain in dB, with a limiter behind it.

    The sample rate is the rate of the output, if the conversion sets one.
    """
    filters = []
    if sample_rate is not None:
        # A resampler behind the limiter can raise peaks above full scale
        # again, so the limiter must work at the rate of the output.
        filters.append(f"aresample={sample_rate}")
    filters.append(f"volume={gain_db}dB")
    # By default the limiter delays the audio by its look-ahead and drops the
    # same time at the end. Its automatic level is a gain of its own.
    filters.append("alimiter=level=false:latency=true")
    return ",".join(filters)


async def async_convert_audio(
    hass: HomeAssistant,
    from_extension: str | None,
    audio_input: AsyncGenerator[bytes] | str | Path,
    to_extension: str | None,
    to_sample_rate: int | None = None,
    to_sample_channels: int | None = None,
    to_sample_bytes: int | None = None,
    to_bitrate: int | None = None,
    *,
    from_pcm_format: PcmFormat | None = None,
    gain_db: float | None = None,
) -> AsyncGenerator[bytes]:
    """Convert audio to a preferred format, using ffmpeg when needed.

    Raw PCM input is given with from_pcm_format instead of from_extension. A
    gain is followed by a limiter, so the audio does not clip.
    """
    from . import get_ffmpeg_manager  # noqa: PLC0415

    ffmpeg_manager = get_ffmpeg_manager(hass)
    is_input_gen = not isinstance(audio_input, (str, Path))

    is_streaming_wav = is_input_gen and from_extension == "wav"
    is_live_input = is_streaming_wav or from_pcm_format is not None

    pcm_format = from_pcm_format
    if is_streaming_wav:
        # Unwrapping the container lets ffmpeg start streaming immediately
        # instead of buffering ahead to inspect the WAV file.
        assert isinstance(audio_input, AsyncGenerator)
        pcm_info, consumed = await _async_read_streaming_wav_header(audio_input)
        audio_input = _async_prepend_audio(
            pcm_info.leftover if pcm_info else consumed, audio_input
        )
        pcm_format = pcm_info.pcm_format if pcm_info else None

    if (
        pcm_format is not None
        and not gain_db
        and to_extension == "wav"
        and pcm_format.sample_width == 2
        and pcm_format.channels <= 2
        and to_sample_rate in (None, pcm_format.sample_rate)
        and to_sample_channels in (None, pcm_format.channels)
        and to_sample_bytes in (None, 2)
    ):
        # ffmpeg would only copy the samples. Write the header ffmpeg writes to
        # a pipe, since readers like the wave module take a data size of 0
        # literally.
        assert isinstance(audio_input, AsyncGenerator)
        block_align = pcm_format.channels * 2
        yield struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            0xFFFFFFFF,
            b"WAVE",
            b"fmt ",
            16,
            _WAV_FORMAT_PCM,
            pcm_format.channels,
            pcm_format.sample_rate,
            pcm_format.sample_rate * block_align,
            block_align,
            16,
            b"data",
            0xFFFFFFFF,
        )
        async for chunk in audio_input:
            yield chunk
        return

    command = [ffmpeg_manager.binary, "-hide_banner", "-loglevel", "error"]
    if pcm_format is not None:
        command.extend(
            [
                "-f",
                pcm_format.ffmpeg_format,
                "-ar",
                str(pcm_format.sample_rate),
                "-ac",
                str(pcm_format.channels),
            ]
        )
    elif from_extension:
        command.extend(["-f", from_extension])

    if is_live_input:
        # The stream parameters are known, so minimize probing latency for live
        # audio.
        command.extend(["-probesize", "32"])

    if is_input_gen:
        # Async generator
        command.extend(["-i", "pipe:0"])
    else:
        # URL or path
        command.extend(["-i", str(audio_input)])

    if to_extension:
        command.extend(["-f", to_extension])

    if to_sample_rate is not None:
        command.extend(["-ar", str(to_sample_rate)])
    if to_sample_channels is not None:
        command.extend(["-ac", str(to_sample_channels)])
    if gain_db:
        command.extend(["-af", audio_gain_filters(gain_db, to_sample_rate)])
    if to_extension == "mp3":
        if to_bitrate is not None:
            # Constant bitrate. Some hardware decoders cannot handle the
            # variable bitrate that -q:a produces.
            command.extend(["-b:a", f"{to_bitrate}k"])
        else:
            # Max quality for MP3.
            command.extend(["-q:a", "0"])
    if to_sample_bytes == 2:
        # 16-bit samples.
        command.extend(["-sample_fmt", "s16"])
    # Do not write the muxer's own encoder metadata; metadata from the input
    # is still copied.
    command.extend(["-fflags", "+bitexact"])
    command.append("pipe:1")  # Send output to stdout.

    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE if is_input_gen else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    writer_task: asyncio.Task | None = None

    if is_input_gen:
        # Input is a generator, so we must manually feed in chunks
        stdin = process.stdin
        if TYPE_CHECKING:
            assert isinstance(audio_input, AsyncGenerator)
            assert stdin is not None

        async def write_input() -> None:
            try:
                async for chunk in audio_input:
                    stdin.write(chunk)
                    await stdin.drain()
            finally:
                stdin.close()

        writer_task = hass.async_create_background_task(
            write_input(), "ffmpeg_audio_conversion"
        )

    stdout = process.stdout
    if TYPE_CHECKING:
        assert stdout is not None
    try:
        while True:
            chunk = await stdout.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        if writer_task is not None:
            # Ensure we wait for the input writer to complete.
            await writer_task

        # Wait for process termination and check for errors.
        retcode = await process.wait()
        if retcode != 0:
            stderr = process.stderr
            if TYPE_CHECKING:
                assert stderr is not None
            stderr_data = await stderr.read()
            # pylint: disable-next=home-assistant-log-and-raise
            _LOGGER.error(stderr_data.decode())
            raise HomeAssistantError(
                f"Unexpected error while running ffmpeg with arguments: {command}. "
                "See log for details."
            )
