"""Test the stream worker corner cases.

Exercise the stream worker functionality by mocking av.open calls to return a
fake media container as well a fake decoded stream in the form of a series of
packets. This is needed as some of these cases can't be encoded using pyav.  It
is preferred to use test_hls.py for example, when possible.

The worker opens the stream source (typically a URL) and gets back a
container that has audio/video streams. The worker iterates over the sequence
of packets and sends them to the appropriate output buffers. Each test
creates a packet sequence, with a mocked output buffer to capture the segments
pushed to the output streams. The packet sequence can be used to exercise
failure modes or corner cases like how out of order packets are handled.
"""

import asyncio
from collections.abc import Callable, Iterator
import fractions
import io
import logging
import math
from pathlib import Path
import threading
from unittest.mock import MagicMock, patch

import av
from av.codec.codec import UnknownCodecError  # pylint: disable=no-name-in-module
import numpy as np
import pytest

from homeassistant.components.stream import KeyFrameConverter, Stream, create_stream
from homeassistant.components.stream.const import (
    ATTR_SETTINGS,
    CONF_LL_HLS,
    CONF_PART_DURATION,
    CONF_SEGMENT_DURATION,
    DOMAIN,
    HLS_PROVIDER,
    MAX_MISSING_DTS,
    PACKETS_TO_WAIT_FOR_AUDIO,
    RECORDER_PROVIDER,
    SEGMENT_DURATION_ADJUSTER,
    TARGET_SEGMENT_DURATION_NON_LL_HLS,
)
from homeassistant.components.stream.core import Orientation, StreamSettings
from homeassistant.components.stream.diagnostics import Diagnostics
from homeassistant.components.stream.exceptions import StreamClientError
from homeassistant.components.stream.worker import (
    StreamEndedError,
    StreamMuxer,
    StreamState,
    StreamWorkerError,
    closing_stream_worker,
    hevc_parameter_set_id,
    hevc_parameter_sets,
    hevc_slice_pps_id,
    stream_worker,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .common import (
    dynamic_stream_settings,
    generate_h264_video,
    generate_h265_video,
    generate_video_with_size_change,
)
from .test_ll_hls import TEST_PART_DURATION

from tests.components.camera.common import EMPTY_8_6_JPEG, mock_turbo_jpeg

_LOGGER = logging.getLogger(__name__)

STREAM_SOURCE = "some-stream-source"
# Formats here are arbitrary, not exercised by tests
AUDIO_STREAM_FORMAT = "mp3"
VIDEO_STREAM_FORMAT = "h264"
VIDEO_FRAME_RATE = 12
VIDEO_TIME_BASE = fractions.Fraction(1 / 90000)
AUDIO_SAMPLE_RATE = 11025
KEYFRAME_INTERVAL = 1  # in seconds
PACKET_DURATION = fractions.Fraction(1, VIDEO_FRAME_RATE)  # in seconds
SEGMENT_DURATION = (
    math.ceil(TARGET_SEGMENT_DURATION_NON_LL_HLS / KEYFRAME_INTERVAL)
    * KEYFRAME_INTERVAL
)  # in seconds
TEST_SEQUENCE_LENGTH = 5 * VIDEO_FRAME_RATE
LONGER_TEST_SEQUENCE_LENGTH = 20 * VIDEO_FRAME_RATE
OUT_OF_ORDER_PACKET_INDEX = 3 * VIDEO_FRAME_RATE
PACKETS_PER_SEGMENT = SEGMENT_DURATION / PACKET_DURATION
SEGMENTS_PER_PACKET = PACKET_DURATION / SEGMENT_DURATION
TIMEOUT = 15


@pytest.fixture
def filename(tmp_path: Path) -> str:
    """Use this filename for the tests."""
    return str(tmp_path / "test.mp4")


@pytest.fixture(autouse=True)
def mock_stream_settings(hass: HomeAssistant) -> None:
    """Set the stream settings data in hass before each test."""
    hass.data[DOMAIN] = {
        ATTR_SETTINGS: StreamSettings(
            ll_hls=False,
            min_segment_duration=TARGET_SEGMENT_DURATION_NON_LL_HLS
            - SEGMENT_DURATION_ADJUSTER,
            part_target_duration=TARGET_SEGMENT_DURATION_NON_LL_HLS,
            hls_advance_part_limit=3,
            hls_part_timeout=TARGET_SEGMENT_DURATION_NON_LL_HLS,
        )
    }


class FakeAvInputStream:
    """A fake pyav Stream."""

    def __init__(self, name, time_base) -> None:
        """Initialize the stream."""
        self.name = name
        self.time_base = time_base
        self.profile = "ignored-profile"

        class FakeCodec:
            name = "aac"

        self.codec = FakeCodec()

        class FakeCodecContext:
            name = "h264"
            extradata = None

        self.codec_context = FakeCodecContext()

    @property
    def type(self):
        """Return packet type."""
        return "video" if self.name == VIDEO_STREAM_FORMAT else "audio"

    def __str__(self) -> str:
        """Return a stream name for debugging."""
        return f"FakePyAvStream<{self.name}, {self.time_base}>"


VIDEO_STREAM = FakeAvInputStream(VIDEO_STREAM_FORMAT, VIDEO_TIME_BASE)
AUDIO_STREAM = FakeAvInputStream(
    AUDIO_STREAM_FORMAT, fractions.Fraction(1 / AUDIO_SAMPLE_RATE)
)


class PacketSequence:
    """Creates packets in a sequence for exercising stream worker behavior.

    A test can create a PacketSequence(N) that will raise a StopIteration after
    N packets.  Each packet has an arbitrary monotomically increasing dts/pts value
    that is parseable by the worker, but a test can manipulate the values to
    exercise corner cases.
    """

    def __init__(self, num_packets) -> None:
        """Initialize the sequence with the number of packets it provides."""
        self.packet = 0
        self.num_packets = num_packets

    def __iter__(self):
        """Reset the sequence."""
        self.packet = 0
        return self

    def __next__(self):
        """Return the next packet."""
        if self.packet >= self.num_packets:
            raise StopIteration
        self.packet += 1

        class FakePacket(bytearray):
            # Be a bytearray so that memoryview works
            def __init__(self) -> None:
                super().__init__(3)

            time_base = VIDEO_TIME_BASE
            dts = round(self.packet * PACKET_DURATION / time_base)
            pts = round(self.packet * PACKET_DURATION / time_base)
            duration = round(PACKET_DURATION / time_base)
            stream = VIDEO_STREAM
            # Pretend we get 1 keyframe every second
            is_keyframe = not (self.packet - 1) % (VIDEO_FRAME_RATE * KEYFRAME_INTERVAL)
            size = 3

            def __str__(self) -> str:
                return (
                    f"FakePacket<stream={self.stream},"
                    f" pts={self.pts}, key={self.is_keyframe}>"
                )

        return FakePacket()


class FakePyAvContainer:
    """A fake container returned by mock av.open for a stream."""

    def __init__(self, video_stream, audio_stream) -> None:
        """Initialize the fake container."""
        # Tests can override this to trigger different worker behavior
        self.packets = PacketSequence(0)

        class FakePyAvStreams:
            video = [video_stream] if video_stream else []
            audio = [audio_stream] if audio_stream else []

        self.streams = FakePyAvStreams()

        class FakePyAvFormat:
            name = "ignored-format"

        self.format = FakePyAvFormat()

    def demux(self, streams):
        """Decode the streams from container, and return a packet sequence."""
        return self.packets

    def close(self):
        """Close the container."""
        return


class FakePyAvBuffer:
    """Holds outputs of the decoded stream for tests to assert on results."""

    def __init__(self) -> None:
        """Initialize the FakePyAvBuffer."""
        self.segments = []
        self.audio_packets = []
        self.video_packets = []
        self.memory_file: io.BytesIO | None = None
        self.mux_side_effects = []
        self.close_side_effect = None

    def add_stream_from_template(self, template, **kwargs):
        """Create an output buffer that captures packets for test to examine."""

        class FakeAvOutputStream:
            def __init__(self, capture_packets) -> None:
                self.capture_packets = capture_packets
                self.type = "ignored-type"

            def close(self):
                return

            def mux(self, packet):
                _LOGGER.debug("Muxed packet: %s", packet)
                self.capture_packets.append(packet)

            def __str__(self) -> str:
                return f"FakeAvOutputStream<{template.name}>"

            def name(self) -> str:
                return "avc1"

        if template.name == AUDIO_STREAM_FORMAT:
            return FakeAvOutputStream(self.audio_packets)
        return FakeAvOutputStream(self.video_packets)

    def mux(self, packet):
        """Capture a packet for tests to examine."""
        if self.mux_side_effects and (side_effect := self.mux_side_effects.pop(0)):
            raise side_effect
        # Forward to appropriate FakeStream
        packet.stream.mux(packet)
        # Make new init/part data available to the worker
        self.memory_file.write(b"\x00\x00\x00\x08moov")

    def close(self):
        """Close the buffer."""
        if self.close_side_effect:
            raise self.close_side_effect
        # Make the final segment data available to the worker
        self.memory_file.write(b"0")

    def capture_output_segment(self, segment):
        """Capture the output segment for tests to inspect."""
        self.segments.append(segment)

    @property
    def complete_segments(self):
        """Return only the complete segments."""
        return [segment for segment in self.segments if segment.complete]


class MockPyAv:
    """Mocks out av.open."""

    def __init__(self, video=True, audio=False) -> None:
        """Initialize the MockPyAv."""
        video_stream = VIDEO_STREAM if video else None
        audio_stream = AUDIO_STREAM if audio else None
        self.container = FakePyAvContainer(
            video_stream=video_stream, audio_stream=audio_stream
        )
        self.capture_buffer = FakePyAvBuffer()
        self.container_options: list[dict[str, str]] = []

    def open(self, stream_source, *args, **kwargs):
        """Return a stream or buffer depending on args."""
        if isinstance(stream_source, io.BytesIO):
            self.capture_buffer.memory_file = stream_source
            self.container_options.append(kwargs.get("container_options", {}))
            return self.capture_buffer
        return self.container


def run_worker(
    hass: HomeAssistant,
    stream: Stream,
    stream_source: str,
    stream_settings: StreamSettings | None = None,
    quit_event: threading.Event | None = None,
) -> None:
    """Run the stream worker under test."""
    stream_state = StreamState(hass, stream.outputs, stream._diagnostics)
    stream_worker(
        stream_source,
        {},
        stream_settings or hass.data[DOMAIN][ATTR_SETTINGS],
        stream_state,
        KeyFrameConverter(hass, stream_settings, dynamic_stream_settings()),
        quit_event or threading.Event(),
    )


async def async_decode_stream(
    hass: HomeAssistant,
    packets: PacketSequence,
    py_av: MockPyAv | None = None,
    stream_settings: StreamSettings | None = None,
) -> FakePyAvBuffer:
    """Start a stream worker that decodes packets into segments."""
    stream = Stream(
        hass,
        STREAM_SOURCE,
        {},
        stream_settings or hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )
    stream.add_provider(HLS_PROVIDER)

    if not py_av:
        py_av = MockPyAv()
    py_av.container.packets = iter(packets)  # Can't be rewound

    with (
        patch("av.open", new=py_av.open),
        patch(
            "homeassistant.components.stream.core.StreamOutput.put",
            side_effect=py_av.capture_buffer.capture_output_segment,
        ),
    ):
        try:
            run_worker(hass, stream, STREAM_SOURCE, stream_settings)
        except StreamEndedError:
            # Tests only use a limited number of packets, then the
            # worker exits as expected. In production, stream ending
            # would be unexpected.
            pass
        finally:
            # Wait for all packets to be flushed even when exceptions are thrown
            await hass.async_block_till_done()

    return py_av.capture_buffer


@pytest.mark.parametrize(
    ("exception", "error_code"),
    [
        # pylint: disable-next=c-extension-no-member
        (av.error.InvalidDataError(-2, "error"), StreamClientError.Other),
        (av.HTTPBadRequestError(400, ""), StreamClientError.BadRequest),
        (av.HTTPUnauthorizedError(401, ""), StreamClientError.Unauthorized),
    ],
)
async def test_stream_open_fails(
    hass: HomeAssistant, exception: Exception, error_code: StreamClientError
) -> None:
    """Test failure on stream open."""
    stream = Stream(
        hass,
        STREAM_SOURCE,
        {},
        hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )
    stream.add_provider(HLS_PROVIDER)
    with patch("av.open") as av_open:
        av_open.side_effect = exception
        with pytest.raises(StreamWorkerError) as err:
            run_worker(hass, stream, STREAM_SOURCE)
        av_open.assert_called_once()
        assert err.value.error_code == error_code


async def test_stream_worker_success(hass: HomeAssistant) -> None:
    """Test a short stream that ends and outputs everything correctly."""
    decoded_stream = await async_decode_stream(
        hass, PacketSequence(TEST_SEQUENCE_LENGTH)
    )
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check number of segments. A segment is only formed when a packet from the next
    # segment arrives, hence the subtraction of one from the sequence length.
    assert len(complete_segments) == int(
        (TEST_SEQUENCE_LENGTH - 1) * SEGMENTS_PER_PACKET
    )
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert len(decoded_stream.video_packets) == TEST_SEQUENCE_LENGTH
    assert len(decoded_stream.audio_packets) == 0


async def test_stream_worker_first_keyframe_mux_fails(
    hass: HomeAssistant,
) -> None:
    """Test an FFmpeg error muxing the first keyframe is handled."""
    py_av = MockPyAv()
    # pylint: disable-next=c-extension-no-member
    py_av.capture_buffer.mux_side_effects = [av.error.ArgumentError(22, "Mux failed")]
    # pylint: disable-next=c-extension-no-member
    py_av.capture_buffer.close_side_effect = av.error.ArgumentError(22, "Close failed")

    with pytest.raises(
        StreamWorkerError, match="Error muxing first keyframe \\(Mux failed\\)"
    ):
        await async_decode_stream(
            hass, PacketSequence(TEST_SEQUENCE_LENGTH), py_av=py_av
        )
    assert py_av.capture_buffer.memory_file.closed


async def test_stream_worker_packet_mux_fails(hass: HomeAssistant) -> None:
    """Test an FFmpeg error muxing a packet is handled."""
    py_av = MockPyAv()
    py_av.capture_buffer.mux_side_effects = [
        None,
        # pylint: disable-next=c-extension-no-member
        av.error.ArgumentError(22, "Mux failed"),
    ]
    # pylint: disable-next=c-extension-no-member
    py_av.capture_buffer.close_side_effect = av.error.ArgumentError(22, "Close failed")

    with pytest.raises(StreamWorkerError, match="Error muxing stream \\(Mux failed\\)"):
        await async_decode_stream(
            hass, PacketSequence(TEST_SEQUENCE_LENGTH), py_av=py_av
        )
    assert py_av.capture_buffer.memory_file.closed


async def test_skip_out_of_order_packet(hass: HomeAssistant) -> None:
    """Skip a single out of order packet."""
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    # for this test, make sure the out of order index doesn't happen on a keyframe
    out_of_order_index = OUT_OF_ORDER_PACKET_INDEX
    if packets[out_of_order_index].is_keyframe:
        out_of_order_index += 1
    # This packet is out of order
    assert not packets[out_of_order_index].is_keyframe
    packets[out_of_order_index].dts = -9090

    decoded_stream = await async_decode_stream(hass, packets)
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # If skipped packet would have been the first packet of a segment, the previous
    # segment will be longer by a packet duration
    # We also may possibly lose a segment due to the shifting pts boundary
    # pylint: disable-next=home-assistant-test-non-deterministic
    if out_of_order_index % PACKETS_PER_SEGMENT == 0:
        # Check duration of affected segment and remove it
        longer_segment_index = int((out_of_order_index - 1) * SEGMENTS_PER_PACKET)
        assert (
            segments[longer_segment_index].duration
            == SEGMENT_DURATION + PACKET_DURATION
        )
        del segments[longer_segment_index]
        # Check number of segments
        assert len(complete_segments) == int(
            (len(packets) - 1 - 1) * SEGMENTS_PER_PACKET - 1
        )
    else:  # Otherwise segment durations and number of segments are unaffected
        # Check number of segments
        assert len(complete_segments) == int((len(packets) - 1) * SEGMENTS_PER_PACKET)
    # Check remaining segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert len(decoded_stream.video_packets) == len(packets) - 1
    assert len(decoded_stream.audio_packets) == 0


async def test_discard_old_packets(hass: HomeAssistant) -> None:
    """Skip a series of out of order packets."""

    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    # Packets after this one are considered out of order
    packets[OUT_OF_ORDER_PACKET_INDEX - 1].dts = round(
        TEST_SEQUENCE_LENGTH / VIDEO_FRAME_RATE / VIDEO_TIME_BASE
    )

    decoded_stream = await async_decode_stream(hass, packets)
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check number of segments
    assert len(complete_segments) == int(
        (OUT_OF_ORDER_PACKET_INDEX - 1) * SEGMENTS_PER_PACKET
    )
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert len(decoded_stream.video_packets) == OUT_OF_ORDER_PACKET_INDEX
    assert len(decoded_stream.audio_packets) == 0


@pytest.mark.parametrize(
    ("shift", "output_ts_offset"),
    [
        # The sequence starts one frame in, so the shifted one starts at 1 frame - 2 s
        pytest.param(
            -2, f"{math.ceil((2 - PACKET_DURATION) * 1_000_000)}us", id="negative-start"
        ),
        pytest.param(0, None, id="positive-start"),
    ],
)
async def test_segment_timestamp_offset(
    hass: HomeAssistant, shift: int, output_ts_offset: str | None
) -> None:
    """Test every segment gets the shift that makes the first one non-negative."""
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    for packet in packets:
        packet.dts += round(shift / VIDEO_TIME_BASE)
        packet.pts += round(shift / VIDEO_TIME_BASE)
    py_av = MockPyAv()

    decoded_stream = await async_decode_stream(hass, packets, py_av=py_av)

    assert len(decoded_stream.complete_segments) > 1
    assert [options.get("output_ts_offset") for options in py_av.container_options] == [
        output_ts_offset
    ] * len(py_av.container_options)


async def test_segment_video_dts_shift(hass: HomeAssistant) -> None:
    """Test each segment records the PTS - DTS of its first keyframe."""
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    for packet in packets:
        packet.pts += 1000

    decoded_stream = await async_decode_stream(hass, packets)

    # The worker gives the first keyframe a PTS equal to its DTS
    assert [segment.video_dts_shift for segment in decoded_stream.segments] == [0] + [
        1000
    ] * (len(decoded_stream.segments) - 1)


@pytest.mark.parametrize(
    "stop_index",
    [
        pytest.param(0, id="before_first_keyframe"),
        pytest.param(OUT_OF_ORDER_PACKET_INDEX, id="while_discarding_old_packets"),
    ],
)
async def test_stop_while_reading_packets(hass: HomeAssistant, stop_index: int) -> None:
    """Test the worker stops reading packets when it is asked to stop."""
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    # Packets after this one are considered out of order
    packets[OUT_OF_ORDER_PACKET_INDEX - 1].dts = round(
        TEST_SEQUENCE_LENGTH / VIDEO_FRAME_RATE / VIDEO_TIME_BASE
    )
    stream = Stream(
        hass,
        STREAM_SOURCE,
        {},
        hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )

    quit_event = threading.Event()

    def packet_source() -> Iterator:
        yield from packets[:stop_index]
        quit_event.set()
        yield from packets[stop_index:]

    source = packet_source()
    py_av = MockPyAv()
    py_av.container.packets = source
    with patch("av.open", new=py_av.open):
        run_worker(hass, stream, STREAM_SOURCE, quit_event=quit_event)
    # Only one packet was read after the stop request
    assert next(source, None) is packets[stop_index + 1]


async def test_packet_overflow(hass: HomeAssistant) -> None:
    """Packet is too far out of order, and looks like overflow, ending stream early."""

    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    # Packet is so far out of order, exceeds max gap and looks like overflow
    packets[OUT_OF_ORDER_PACKET_INDEX].dts = -9000000

    py_av = MockPyAv()
    with pytest.raises(StreamWorkerError, match=r"Timestamp discontinuity detected"):
        await async_decode_stream(hass, packets, py_av=py_av)
    decoded_stream = py_av.capture_buffer
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check number of segments
    assert len(complete_segments) == int(
        (OUT_OF_ORDER_PACKET_INDEX - 1) * SEGMENTS_PER_PACKET
    )
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert len(decoded_stream.video_packets) == OUT_OF_ORDER_PACKET_INDEX
    assert len(decoded_stream.audio_packets) == 0


async def test_skip_initial_bad_packets(hass: HomeAssistant) -> None:
    """Tests a small number of initial "bad" packets with missing dts."""

    num_packets = LONGER_TEST_SEQUENCE_LENGTH
    packets = list(PacketSequence(num_packets))
    num_bad_packets = MAX_MISSING_DTS - 1
    for i in range(num_bad_packets):
        packets[i].dts = None

    decoded_stream = await async_decode_stream(hass, packets)
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert (
        len(decoded_stream.video_packets)
        == num_packets
        - math.ceil(num_bad_packets / (VIDEO_FRAME_RATE * KEYFRAME_INTERVAL))
        * VIDEO_FRAME_RATE
        * KEYFRAME_INTERVAL
    )
    # Check number of segments
    assert len(complete_segments) == int(
        (len(decoded_stream.video_packets) - 1) * SEGMENTS_PER_PACKET
    )
    assert len(decoded_stream.audio_packets) == 0


async def test_repair_initial_keyframe_missing_dts(hass: HomeAssistant) -> None:
    """Test a missing DTS on the initial keyframe is repaired."""

    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    first_packet = packets[0]
    assert first_packet.is_keyframe
    expected_dts = first_packet.dts
    first_packet.dts = first_packet.pts = None

    decoded_stream = await async_decode_stream(hass, packets)

    assert len(decoded_stream.video_packets) == len(packets)
    assert decoded_stream.video_packets[0].dts == expected_dts
    assert decoded_stream.video_packets[0].pts == expected_dts
    assert len(decoded_stream.audio_packets) == 0


async def test_too_many_initial_bad_packets_fails(hass: HomeAssistant) -> None:
    """Test initial bad packets are too high, causing it to never start."""

    num_packets = LONGER_TEST_SEQUENCE_LENGTH
    packets = list(PacketSequence(num_packets))
    num_bad_packets = MAX_MISSING_DTS + 1
    for i in range(num_bad_packets):
        packets[i].dts = None

    py_av = MockPyAv()
    with pytest.raises(StreamWorkerError, match=r"No dts"):
        await async_decode_stream(hass, packets, py_av=py_av)
    decoded_stream = py_av.capture_buffer
    segments = decoded_stream.segments
    assert len(segments) == 0
    assert len(decoded_stream.video_packets) == 0
    assert len(decoded_stream.audio_packets) == 0


async def test_skip_missing_dts(hass: HomeAssistant) -> None:
    """Test packets in the middle of the stream missing DTS are skipped."""

    num_packets = LONGER_TEST_SEQUENCE_LENGTH
    packets = list(PacketSequence(num_packets))
    bad_packet_start = int(LONGER_TEST_SEQUENCE_LENGTH / 2)
    num_bad_packets = MAX_MISSING_DTS - 1
    for i in range(bad_packet_start, bad_packet_start + num_bad_packets):
        if packets[i].is_keyframe:
            num_bad_packets -= 1
            continue
        packets[i].dts = None

    decoded_stream = await async_decode_stream(hass, packets)
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations (not counting the last segment)
    assert sum(segment.duration for segment in complete_segments) >= len(segments) - 1
    assert len(decoded_stream.video_packets) == num_packets - num_bad_packets
    assert len(decoded_stream.audio_packets) == 0


async def test_too_many_bad_packets(hass: HomeAssistant) -> None:
    """Test bad packets are too many, causing it to end."""

    num_packets = LONGER_TEST_SEQUENCE_LENGTH
    packets = list(PacketSequence(num_packets))
    bad_packet_start = int(LONGER_TEST_SEQUENCE_LENGTH / 2)
    num_bad_packets = MAX_MISSING_DTS + 1
    for i in range(bad_packet_start, bad_packet_start + num_bad_packets):
        packets[i].dts = None

    py_av = MockPyAv()
    with pytest.raises(StreamWorkerError, match=r"No dts"):
        await async_decode_stream(hass, packets, py_av=py_av)
    decoded_stream = py_av.capture_buffer
    complete_segments = decoded_stream.complete_segments
    assert len(complete_segments) == int((bad_packet_start - 1) * SEGMENTS_PER_PACKET)
    assert len(decoded_stream.video_packets) == bad_packet_start
    assert len(decoded_stream.audio_packets) == 0


async def test_no_video_stream(hass: HomeAssistant) -> None:
    """Test no video stream in the container means no resulting output."""
    py_av = MockPyAv(video=False)

    with pytest.raises(StreamWorkerError, match=r"Stream has no video"):
        await async_decode_stream(
            hass, PacketSequence(TEST_SEQUENCE_LENGTH), py_av=py_av
        )
    decoded_stream = py_av.capture_buffer
    # Note: This failure scenario does not output an end of stream
    segments = decoded_stream.segments
    assert len(segments) == 0
    assert len(decoded_stream.video_packets) == 0
    assert len(decoded_stream.audio_packets) == 0


async def test_audio_packets_not_found(hass: HomeAssistant) -> None:
    """Set up an audio stream, but no audio packets are found."""
    py_av = MockPyAv(audio=True)

    num_packets = PACKETS_TO_WAIT_FOR_AUDIO + 1
    packets = PacketSequence(num_packets)  # Contains only video packets

    decoded_stream = await async_decode_stream(hass, packets, py_av=py_av)
    complete_segments = decoded_stream.complete_segments
    assert len(complete_segments) == int((num_packets - 1) * SEGMENTS_PER_PACKET)
    assert len(decoded_stream.video_packets) == num_packets
    assert len(decoded_stream.audio_packets) == 0


async def test_audio_is_first_packet(hass: HomeAssistant) -> None:
    """Set up an audio stream and audio packet is the first packet in the stream."""
    py_av = MockPyAv(audio=True)

    num_packets = PACKETS_TO_WAIT_FOR_AUDIO + 1
    packets = list(PacketSequence(num_packets))
    # Pair up an audio packet for each video packet
    packets[0].stream = AUDIO_STREAM
    packets[0].dts = round(packets[1].dts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)
    packets[0].pts = round(packets[1].pts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)
    packets[1].is_keyframe = True  # Move the video keyframe from packet 0 to packet 1
    packets[2].stream = AUDIO_STREAM
    packets[2].dts = round(packets[3].dts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)
    packets[2].pts = round(packets[3].pts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)

    decoded_stream = await async_decode_stream(hass, packets, py_av=py_av)
    complete_segments = decoded_stream.complete_segments
    # The audio packets are segmented with the video packets
    assert len(complete_segments) == int((num_packets - 2 - 1) * SEGMENTS_PER_PACKET)
    assert len(decoded_stream.video_packets) == num_packets - 2
    assert len(decoded_stream.audio_packets) == 1


async def test_audio_packets_found(hass: HomeAssistant) -> None:
    """Set up an audio stream and audio packets are found at the start of the stream."""
    py_av = MockPyAv(audio=True)

    num_packets = PACKETS_TO_WAIT_FOR_AUDIO + 1
    packets = list(PacketSequence(num_packets))
    packets[1].stream = AUDIO_STREAM
    packets[1].dts = round(packets[0].dts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)
    packets[1].pts = round(packets[0].pts * VIDEO_TIME_BASE * AUDIO_SAMPLE_RATE)

    decoded_stream = await async_decode_stream(hass, packets, py_av=py_av)
    complete_segments = decoded_stream.complete_segments
    # The audio packet above is buffered with the video packet
    assert len(complete_segments) == int((num_packets - 1 - 1) * SEGMENTS_PER_PACKET)
    assert len(decoded_stream.video_packets) == num_packets - 1
    assert len(decoded_stream.audio_packets) == 1


@pytest.mark.parametrize(
    ("shift", "audio_packets"),
    [
        pytest.param(-2, 1, id="negative-start"),
        pytest.param(-PACKET_DURATION, 1, id="zero-start"),
        pytest.param(0, 2, id="positive-start"),
    ],
)
async def test_audio_before_first_video_frame(
    hass: HomeAssistant, shift: fractions.Fraction | int, audio_packets: int
) -> None:
    """Test audio that would be negative in the output is dropped.

    Two audio packets follow the first keyframe, 50 ms before it and at it.
    """
    py_av = MockPyAv(audio=True)
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH + 2))
    for packet in packets:
        packet.dts += round(shift / VIDEO_TIME_BASE)
        packet.pts += round(shift / VIDEO_TIME_BASE)
    # The worker moves the first keyframe to one frame before the second one
    video_start = PACKET_DURATION + shift
    for offset in (0, fractions.Fraction(-1, 20)):
        audio = packets.pop()
        audio.stream = AUDIO_STREAM
        audio.is_keyframe = False
        audio.dts = audio.pts = round((video_start + offset) * AUDIO_SAMPLE_RATE)
        packets.insert(1, audio)

    decoded_stream = await async_decode_stream(hass, packets, py_av=py_av)

    assert len(decoded_stream.audio_packets) == audio_packets


async def test_pts_out_of_order(hass: HomeAssistant) -> None:
    """Test pts can be out of order and still be valid."""

    # Create a sequence of packets with some out of order pts
    packets = list(PacketSequence(TEST_SEQUENCE_LENGTH))
    for i, _ in enumerate(packets):
        if i % PACKETS_PER_SEGMENT == 1:
            packets[i].pts = packets[i - 1].pts - 1
            packets[i].is_keyframe = False

    decoded_stream = await async_decode_stream(hass, packets)
    segments = decoded_stream.segments
    complete_segments = decoded_stream.complete_segments
    # Check number of segments
    assert len(complete_segments) == int(
        (TEST_SEQUENCE_LENGTH - 1) * SEGMENTS_PER_PACKET
    )
    # Check sequence numbers
    assert all(segments[i].sequence == i for i in range(len(segments)))
    # Check segment durations
    assert all(s.duration == SEGMENT_DURATION for s in complete_segments)
    assert len(decoded_stream.video_packets) == len(packets)
    assert len(decoded_stream.audio_packets) == 0


async def test_stream_stopped_while_decoding(hass: HomeAssistant) -> None:
    """Tests that worker quits when stop() is called while decoding."""
    # Add some synchronization so that the test can pause the background
    # worker. When the worker is stopped, the test invokes stop() which
    # will cause the worker thread to exit once it enters the decode
    # loop
    worker_open = threading.Event()
    worker_wake = threading.Event()

    stream = Stream(
        hass,
        STREAM_SOURCE,
        {},
        hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )
    stream.add_provider(HLS_PROVIDER)

    py_av = MockPyAv()
    py_av.container.packets = PacketSequence(TEST_SEQUENCE_LENGTH)

    def blocking_open(stream_source, *args, **kwargs):
        # Let test know the thread is running
        worker_open.set()
        # Block worker thread until test wakes up
        worker_wake.wait()
        return py_av.open(stream_source, args, kwargs)

    with patch("av.open", new=blocking_open):
        await stream.start()
        assert worker_open.wait(TIMEOUT)
        # Note: There is a race here where the worker could start as soon
        # as the wake event is sent, completing all decode work.
        worker_wake.set()
        await stream.stop()

    # Stream is still considered available when the worker was still
    # active and asked to stop
    assert stream.available


async def test_update_stream_source(hass: HomeAssistant) -> None:
    """Tests that the worker is re-invoked when the stream source is updated."""
    worker_open = threading.Event()
    worker_wake = threading.Event()

    stream = Stream(
        hass,
        STREAM_SOURCE,
        {},
        hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )
    stream.add_provider(HLS_PROVIDER)
    # Note that retries are disabled by default in tests, however
    # the stream is "restarted" when the stream source is updated.

    py_av = MockPyAv()
    py_av.container.packets = PacketSequence(TEST_SEQUENCE_LENGTH)

    last_stream_source = None

    def blocking_open(stream_source, *args, **kwargs):
        nonlocal last_stream_source
        if not isinstance(stream_source, io.BytesIO):
            last_stream_source = stream_source
            # Let test know the thread is running
            worker_open.set()
            # Block worker thread until test wakes up
            worker_wake.wait()
        return py_av.open(stream_source, args, kwargs)

    with patch("av.open", new=blocking_open):
        await stream.start()
        assert worker_open.wait(TIMEOUT)
        assert last_stream_source == STREAM_SOURCE
        assert stream.available

        # Update the stream source, then the test wakes up the worker and assert
        # that it re-opens the new stream (the test again waits on thread_started)
        worker_open.clear()
        stream.update_source(STREAM_SOURCE + "-updated-source")
        worker_wake.set()
        assert worker_open.wait(TIMEOUT)
        assert last_stream_source == STREAM_SOURCE + "-updated-source"
        worker_wake.set()
        assert stream.available

        # Cleanup
        await stream.stop()


test_worker_log_cases = (
    ("https://abcd:efgh@foo.bar", "https://****:****@foo.bar"),
    (
        "https://foo.bar/baz?user=abcd&password=efgh",
        "https://foo.bar/baz?user=****&password=****",
    ),
    (
        "https://foo.bar/baz?param1=abcd&param2=efgh",
        "https://foo.bar/baz?param1=abcd&param2=efgh",
    ),
    (
        "https://foo.bar/baz?param1=abcd&password=efgh",
        "https://foo.bar/baz?param1=abcd&password=****",
    ),
)


@pytest.mark.parametrize(("stream_url", "redacted_url"), test_worker_log_cases)
async def test_worker_log(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, stream_url, redacted_url
) -> None:
    """Test that the worker logs the url without username and password."""
    stream = Stream(
        hass,
        stream_url,
        {},
        hass.data[DOMAIN][ATTR_SETTINGS],
        dynamic_stream_settings(),
    )
    stream.add_provider(HLS_PROVIDER)

    with patch("av.open") as av_open:
        # pylint: disable-next=c-extension-no-member
        av_open.side_effect = av.error.InvalidDataError(
            code=-2, message="Invalid data", filename=stream_url
        )
        with pytest.raises(StreamWorkerError) as err:
            run_worker(hass, stream, stream_url)
        await hass.async_block_till_done()
    assert str(err.value) == f"Error opening stream (Invalid data, {redacted_url})"
    assert stream_url not in caplog.text


@pytest.fixture
def worker_finished_stream():
    """Fixture that helps call a stream and wait for the worker to finish."""
    worker_finished = asyncio.Event()

    class MockStream(Stream):
        """Mock Stream so we can patch remove_provider."""

        async def remove_provider(self, provider):
            """Add a finished event to Stream.remove_provider."""
            await Stream.remove_provider(self, provider)
            worker_finished.set()

    return worker_finished, MockStream


async def test_durations(hass: HomeAssistant, worker_finished_stream) -> None:
    """Test that the duration metadata matches the media."""

    # Use a target part duration which has a slight mismatch
    # with the incoming frame rate to better expose problems.
    target_part_duration = TEST_PART_DURATION - 0.01
    await async_setup_component(
        hass,
        DOMAIN,
        {
            "stream": {
                CONF_LL_HLS: True,
                CONF_SEGMENT_DURATION: SEGMENT_DURATION,
                CONF_PART_DURATION: target_part_duration,
            }
        },
    )

    source = generate_h264_video(
        duration=round(SEGMENT_DURATION + target_part_duration + 1)
    )
    worker_finished, mock_stream = worker_finished_stream

    with patch("homeassistant.components.stream.Stream", wraps=mock_stream):
        stream = create_stream(
            hass, source, {}, dynamic_stream_settings(), stream_label="camera"
        )

    recorder_output = stream.add_provider(RECORDER_PROVIDER, timeout=30)
    await stream.start()
    await worker_finished.wait()

    complete_segments = list(recorder_output.get_segments())[:-1]

    assert len(complete_segments) >= 1

    # check that the Part duration metadata matches the durations in the media
    running_metadata_duration = 0
    for segment in complete_segments:
        av_segment = av.open(io.BytesIO(segment.init + segment.get_data()))
        av_segment.close()
        for part_num, part in enumerate(segment.parts):
            av_part = av.open(io.BytesIO(segment.init + part.data))
            running_metadata_duration += part.duration
            # av_part.duration actually returns the dts of the first packet of the next
            # av_part. When we normalize this by av.time_base we get the running
            # duration of the media.
            # The metadata duration may differ slightly from the media duration.
            # The worker has some flexibility of where to set each metadata boundary,
            # and when the media's duration is slightly too long or too short, the
            # metadata duration may be adjusted up or down.
            # We check here that the divergence between the metadata duration and the
            # media duration is not too large (2 frames seems reasonable here).
            assert math.isclose(
                (av_part.duration - av_part.start_time) / av.time_base,
                part.duration,
                abs_tol=2 / av_part.streams.video[0].average_rate + 1e-6,
            )
            # Also check that the sum of the durations so far matches the last dts
            # in the media.
            assert math.isclose(
                running_metadata_duration,
                av_part.duration / av.time_base,
                abs_tol=1e-6,
            )
            # And check that the metadata duration is between 0.85x and 1.0x of
            # the part target duration
            if not (part.has_keyframe or part_num == len(segment.parts) - 1):
                assert part.duration > 0.85 * target_part_duration - 1e-6
            assert part.duration < target_part_duration + 1e-6
            av_part.close()
    # check that the Part durations are consistent with the Segment durations
    for segment in complete_segments:
        assert math.isclose(
            sum(part.duration for part in segment.parts),
            segment.duration,
            abs_tol=1e-6,
        )

    await stream.stop()


async def test_has_keyframe(
    hass: HomeAssistant, h264_video, worker_finished_stream
) -> None:
    """Test that the has_keyframe metadata matches the media."""
    await async_setup_component(
        hass,
        DOMAIN,
        {
            "stream": {
                CONF_LL_HLS: True,
                CONF_SEGMENT_DURATION: SEGMENT_DURATION,
                # Our test video has keyframes every second. Use
                # smaller parts so we have more part boundaries to
                # better test keyframe logic.
                CONF_PART_DURATION: 0.25,
            }
        },
    )

    worker_finished, mock_stream = worker_finished_stream

    with patch("homeassistant.components.stream.Stream", wraps=mock_stream):
        stream = create_stream(
            hass, h264_video, {}, dynamic_stream_settings(), stream_label="camera"
        )

    recorder_output = stream.add_provider(RECORDER_PROVIDER, timeout=30)
    await stream.start()
    await worker_finished.wait()

    complete_segments = list(recorder_output.get_segments())[:-1]

    assert len(complete_segments) >= 1

    # check that the Part has_keyframe metadata matches the keyframes in the media
    for segment in complete_segments:
        for part in segment.parts:
            av_part = av.open(io.BytesIO(segment.init + part.data))
            media_has_keyframe = any(
                packet.is_keyframe for packet in av_part.demux(av_part.streams.video[0])
            )
            av_part.close()
            assert part.has_keyframe == media_has_keyframe

    await stream.stop()


async def test_h265_video_is_hvc1(hass: HomeAssistant, worker_finished_stream) -> None:
    """Test that a h265 video gets muxed as hvc1."""
    await async_setup_component(
        hass,
        DOMAIN,
        {
            "stream": {
                CONF_LL_HLS: True,
                CONF_SEGMENT_DURATION: SEGMENT_DURATION,
                CONF_PART_DURATION: TEST_PART_DURATION,
            }
        },
    )

    source = generate_h265_video()

    worker_finished, mock_stream = worker_finished_stream
    with patch("homeassistant.components.stream.Stream", wraps=mock_stream):
        stream = create_stream(
            hass, source, {}, dynamic_stream_settings(), stream_label="camera"
        )

    recorder_output = stream.add_provider(RECORDER_PROVIDER, timeout=30)
    await stream.start()
    await worker_finished.wait()

    complete_segments = list(recorder_output.get_segments())[:-1]
    assert len(complete_segments) >= 1

    segment = complete_segments[0]
    part = segment.parts[0]
    av_part = av.open(io.BytesIO(segment.init + part.data))
    assert av_part.streams.video[0].codec_tag == "hvc1"
    av_part.close()

    await stream.stop()

    assert stream.get_diagnostics() == {
        "container_format": "mov,mp4,m4a,3gp,3g2,mj2",
        "keepalive": False,
        "orientation": Orientation.NO_TRANSFORM,
        "start_worker": 1,
        "video_codec": "hevc",
        "worker_error": 1,
    }


@pytest.mark.parametrize(
    ("change", "cut_short"),
    [
        # A segment ends at the first keyframe after 1.9 s, or at the change
        pytest.param(5, [False, False, True, False, False], id="within-segment"),
        pytest.param(4, [False, False, False], id="at-segment-end"),
    ],
)
async def test_h265_size_change_cuts_segment(
    hass: HomeAssistant,
    worker_finished_stream: tuple[asyncio.Event, type[Stream]],
    change: int,
    cut_short: list[bool],
) -> None:
    """Test only a segment that a size change ends early is marked as cut short."""
    await async_setup_component(hass, DOMAIN, {"stream": {CONF_LL_HLS: False}})
    source = generate_video_with_size_change(
        "libx265", [(480, 320), (640, 480)], duration=change
    )

    worker_finished, mock_stream = worker_finished_stream
    with patch("homeassistant.components.stream.Stream", wraps=mock_stream):
        stream = create_stream(hass, source, {}, dynamic_stream_settings())
        recorder_output = stream.add_provider(RECORDER_PROVIDER, timeout=30)
        await stream.start()
        await worker_finished.wait()

    segments = recorder_output.get_segments()
    assert [segment.cut_short for segment in segments] == cut_short
    assert {segment.stream_id for segment in segments} == {0, 1}
    await stream.stop()


async def test_h265_repeated_parameter_sets(
    hass: HomeAssistant,
    worker_finished_stream: tuple[asyncio.Event, type[Stream]],
) -> None:
    """Test keyframes that repeat their parameter sets are not decoded."""
    await async_setup_component(hass, DOMAIN, {"stream": {}})
    source = generate_video_with_size_change("libx265", [(480, 320)], duration=5)

    worker_finished, mock_stream = worker_finished_stream
    with (
        patch("homeassistant.components.stream.Stream", wraps=mock_stream),
        patch(
            "homeassistant.components.stream.worker.hevc_keyframe_format"
        ) as mock_format,
    ):
        stream = create_stream(hass, source, {}, dynamic_stream_settings())
        recorder_output = stream.add_provider(RECORDER_PROVIDER, timeout=30)
        await stream.start()
        await worker_finished.wait()

    assert {segment.stream_id for segment in recorder_output.get_segments()} == {0}
    mock_format.assert_not_called()
    await stream.stop()


async def test_get_image(hass: HomeAssistant, h264_video, filename) -> None:
    """Test getting an image from the stream."""
    await async_setup_component(hass, DOMAIN, {"stream": {}})

    # Since libjpeg-turbo is not installed on the CI runner, we use a mock
    with patch(
        "homeassistant.components.camera.TurboJPEGSingleton"
    ) as mock_turbo_jpeg_singleton:
        mock_turbo_jpeg_singleton.instance.return_value = mock_turbo_jpeg()
        stream = create_stream(hass, h264_video, {}, dynamic_stream_settings())

    worker_wake = threading.Event()

    temp_av_open = av.open

    def blocking_open(stream_source, *args, **kwargs):
        # Block worker thread until test wakes up
        worker_wake.wait()
        return temp_av_open(stream_source, *args, **kwargs)

    with (
        patch.object(hass.config, "is_allowed_path", return_value=True),
        patch("av.open", new=blocking_open),
    ):
        make_recording = hass.async_create_task(stream.async_record(filename))
        assert stream._keyframe_converter._image is None
        # async_get_image should not work because there is no keyframe yet
        assert not await stream.async_get_image()
        # async_get_image should work if called with wait_for_next_keyframe=True
        next_keyframe_request = hass.async_create_task(
            stream.async_get_image(wait_for_next_keyframe=True)
        )
        worker_wake.set()
        await make_recording

    assert await next_keyframe_request == EMPTY_8_6_JPEG

    assert await stream.async_get_image() == EMPTY_8_6_JPEG

    await stream.stop()


async def test_worker_disable_ll_hls(hass: HomeAssistant) -> None:
    """Test that the worker disables ll-hls for hls inputs."""
    stream_settings = StreamSettings(
        ll_hls=True,
        min_segment_duration=TARGET_SEGMENT_DURATION_NON_LL_HLS
        - SEGMENT_DURATION_ADJUSTER,
        part_target_duration=TARGET_SEGMENT_DURATION_NON_LL_HLS,
        hls_advance_part_limit=3,
        hls_part_timeout=TARGET_SEGMENT_DURATION_NON_LL_HLS,
    )
    py_av = MockPyAv()
    py_av.container.format.name = "hls"
    await async_decode_stream(
        hass,
        PacketSequence(TEST_SEQUENCE_LENGTH),
        py_av=py_av,
        stream_settings=stream_settings,
    )
    assert stream_settings.ll_hls is False


async def test_get_image_rotated(hass: HomeAssistant, h264_video, filename) -> None:
    """Test getting a rotated image."""
    await async_setup_component(hass, DOMAIN, {"stream": {}})

    # Since libjpeg-turbo is not installed on the CI runner, we use a mock
    with patch(
        "homeassistant.components.camera.TurboJPEGSingleton"
    ) as mock_turbo_jpeg_singleton:
        mock_turbo_jpeg_singleton.instance.return_value = mock_turbo_jpeg()
        for orientation in (Orientation.NO_TRANSFORM, Orientation.ROTATE_RIGHT):
            stream = create_stream(hass, h264_video, {}, dynamic_stream_settings())
            stream.dynamic_stream_settings.orientation = orientation

            # Both recordings must capture the same frame for the comparison
            # below to hold, so drop every keyframe after the first. Each frame
            # of the test video has different content, and the worker keeps
            # stashing keyframes while the recording task is awaited.
            keyframe_converter = stream._keyframe_converter
            stash_keyframe_packet = keyframe_converter.stash_keyframe_packet
            first_keyframe_stashed = threading.Event()

            def stash_first_keyframe_packet(
                packet: av.Packet,
                stash: Callable[[av.Packet], None] = stash_keyframe_packet,
                stashed: threading.Event = first_keyframe_stashed,
            ) -> None:
                if stashed.is_set():
                    return
                stashed.set()
                stash(packet)

            keyframe_converter.stash_keyframe_packet = stash_first_keyframe_packet

            with patch.object(hass.config, "is_allowed_path", return_value=True):
                make_recording = hass.async_create_task(stream.async_record(filename))
                await make_recording
            assert stream._keyframe_converter._image is None

            assert await stream.async_get_image() == EMPTY_8_6_JPEG
            await stream.stop()
        assert (
            np.rot90(
                mock_turbo_jpeg_singleton.instance.return_value.encode.call_args_list[
                    0
                ][0][0]
            )
            == mock_turbo_jpeg_singleton.instance.return_value.encode.call_args_list[1][
                0
            ][0]
        ).all()


def test_add_stream_from_template_happy_path() -> None:
    """Test add_stream_from_template returns stream directly on success."""
    template = MagicMock(spec=av.VideoStream)
    expected_stream = MagicMock(spec=av.VideoStream)
    container = MagicMock()
    container.add_stream_from_template.return_value = expected_stream

    result = StreamMuxer._add_stream_from_template(container, template)

    assert result is expected_stream
    container.add_stream_from_template.assert_called_once_with(template)


def test_add_stream_from_template_decoder_only_fallback() -> None:
    """Test decoder-only codecs fall back to opaque=True.

    When a video stream uses a decoder-only codec like libdav1d (AV1),
    add_stream_from_template raises UnknownCodecError because no matching
    encoder exists. The worker retries with opaque=True to bypass the
    encoder lookup.
    """
    template = MagicMock(spec=av.VideoStream)
    expected_stream = MagicMock(spec=av.VideoStream)
    container = MagicMock()
    container.add_stream_from_template.side_effect = [
        UnknownCodecError("libdav1d"),
        expected_stream,
    ]

    result = StreamMuxer._add_stream_from_template(container, template)

    assert result is expected_stream
    assert container.add_stream_from_template.call_args_list == [
        ((template,), {}),
        ((template,), {"opaque": True}),
    ]


def hevc_nal_unit(nal_type: int, bits: str) -> bytes:
    """Return a NAL unit with the RBSP bits, stop bit and emulation prevention."""
    bits += "1"
    bits += "0" * (-len(bits) % 8)
    nal_unit = bytearray([nal_type << 1, 1])
    zeros = 0
    for byte in int(bits, 2).to_bytes(len(bits) // 8):
        if zeros >= 2 and byte <= 3:
            nal_unit.append(3)
            zeros = 0
        nal_unit.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(nal_unit)


# Unsigned Exp-Golomb codes
UE_0, UE_1, UE_2, UE_5 = "1", "010", "011", "00110"
# Profile_tier_level() general part: 88 profile bits, 8 level bits
GENERAL_PTL = "0" * 88 + "01011101"
# SPS VPS ID 0, sps_max_sub_layers_minus1, sps_temporal_id_nesting_flag
SPS_ONE_LAYER = "00000001"
SPS_THREE_SUB_LAYERS = "00000100"


@pytest.mark.parametrize(
    ("nal_type", "bits", "parameter_set_id"),
    [
        pytest.param(32, "0011" + "1" * 12, 3, id="vps"),
        pytest.param(34, UE_0 + UE_0, 0, id="pps-0"),
        pytest.param(34, UE_5 + UE_0, 5, id="pps-5"),
        # One layer; the zero profile bits need emulation prevention bytes
        pytest.param(33, SPS_ONE_LAYER + GENERAL_PTL + UE_5, 5, id="sps"),
        # Three sub-layers: profile and level of the first, level of the second
        pytest.param(
            33,
            SPS_THREE_SUB_LAYERS
            + GENERAL_PTL
            + "1101"
            + "0" * 12
            + "1" * 88
            + "0" * 8
            + "1" * 8
            + UE_2,
            2,
            id="sps-sub-layers",
        ),
    ],
)
def test_hevc_parameter_set_id(nal_type: int, bits: str, parameter_set_id: int) -> None:
    """Test the ID of a VPS, SPS or PPS NAL unit."""
    assert hevc_parameter_set_id(nal_type, hevc_nal_unit(nal_type, bits)) == (
        parameter_set_id
    )


@pytest.mark.parametrize(
    ("nal_units", "pps_id"),
    [
        # An IDR slice: first slice flag, prior pictures flag, PPS ID
        pytest.param([(34, UE_0 + UE_0), (19, "10" + UE_5)], 5, id="slice"),
        pytest.param([(19, "11" + UE_0), (19, "00" + UE_5)], 0, id="first-slice"),
        pytest.param([(34, UE_5 + UE_0)], None, id="no-slice"),
        pytest.param([(19, "10" + "0" * 20)], None, id="truncated-slice"),
    ],
)
def test_hevc_slice_pps_id(
    nal_units: list[tuple[int, str]], pps_id: int | None
) -> None:
    """Test the PPS ID of a keyframe's first slice."""
    keyframe = b"".join(
        b"\x00\x00\x01" + hevc_nal_unit(nal_type, bits) for nal_type, bits in nal_units
    )
    assert hevc_slice_pps_id(keyframe) == pps_id


def test_known_parameter_sets_switch() -> None:
    """Test a switch between parameter sets that the extradata holds from the start."""
    source = generate_video_with_size_change(
        "libx265", [(480, 320), (640, 480)], duration=1, separate_ids=True
    )
    with av.open(source) as container:
        first, second = [
            packet for packet in container.demux(video=0) if packet.is_keyframe
        ]
    video_stream = MagicMock(spec=av.VideoStream)
    video_stream.name = "hevc"
    video_stream.codec_context.extradata = b"".join(
        b"\x00\x00\x01" + nal_unit
        for packet in (first, second)
        for nal_unit in hevc_parameter_sets(bytes(packet)).values()
    )
    muxer = StreamMuxer(
        MagicMock(), video_stream, None, None, MagicMock(), dynamic_stream_settings()
    )

    assert not muxer._parameter_sets_changed(first)
    # A switch that does not decode is tried again on the next keyframe
    with patch(
        "homeassistant.components.stream.worker.hevc_keyframe_format",
        side_effect=ValueError,
    ):
        assert not muxer._parameter_sets_changed(second)
    assert muxer._parameter_sets_changed(second)
    assert not muxer._parameter_sets_changed(second)
    assert muxer._parameter_sets_changed(first)


def _rounded_part_muxer(codec: str, part_target_duration: float = 1) -> StreamMuxer:
    """Return a muxer that hands its parts over at once."""
    hass = MagicMock()
    hass.loop.call_soon_threadsafe = lambda target, *args: target(*args)
    video_stream = MagicMock(spec=av.VideoStream)
    video_stream.name = codec
    video_stream.time_base = fractions.Fraction(1, 1000)
    settings = StreamSettings(
        ll_hls=True,
        min_segment_duration=5.9,
        part_target_duration=part_target_duration,
        hls_advance_part_limit=3,
        hls_part_timeout=2,
    )
    return StreamMuxer(hass, video_stream, None, None, MagicMock(), settings)


def _video_packet(
    muxer: StreamMuxer, dts: int, is_keyframe: bool = False, time_base: int = 1000
) -> MagicMock:
    """Return a video packet of the muxer's input stream."""
    return MagicMock(
        spec=av.Packet,
        stream=muxer._input_video_stream,
        time_base=fractions.Fraction(1, time_base),
        dts=dts,
        pts=dts,
        is_keyframe=is_keyframe,
    )


@pytest.mark.parametrize(
    ("segment_end", "expected"),
    [
        pytest.param(820, [(0.82, b"firstlast")], id="before-rounded-end"),
        pytest.param(850, [(0.85, b"firstlast")], id="at-rounded-end"),
        pytest.param(900, [(0.85, b"first"), (0.05, b"last")], id="after-rounded-end"),
    ],
)
def test_last_part_after_rounded_part(
    segment_end: int, expected: list[tuple[float, bytes]]
) -> None:
    """Test the parts of a segment end with it after a part that is rounded up."""
    muxer = _rounded_part_muxer("h264")
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        # 0.8 s is rounded up to 0.85 of the part target duration
        muxer.check_flush_part(_video_packet(muxer, 800))
        segment.async_add_part.assert_not_called()
        muxer._memory_file.write(b"last")
        muxer.flush(_video_packet(muxer, segment_end), last_part=True)

    parts = [call.args[0] for call in segment.async_add_part.call_args_list]
    assert [(pytest.approx(part.duration), part.data) for part in parts] == expected
    assert segment.async_add_part.call_args.args[1] == segment_end / 1000


@pytest.mark.parametrize(
    ("keyframe", "segment_end", "expected"),
    [
        pytest.param(
            False, 840, [(0.84, b"firstsecondlast")], id="segment-ends-before"
        ),
        pytest.param(
            False,
            900,
            [(0.85, b"first"), (0.05, b"secondlast")],
            id="segment-ends-after",
        ),
        pytest.param(
            True, 900, [(0.85, b"first"), (0.05, b"secondlast")], id="keyframe"
        ),
    ],
)
def test_fragment_before_rounded_part_end(
    keyframe: bool, segment_end: int, expected: list[tuple[float, bytes]]
) -> None:
    """Test a fragment that ends before the rounded up end of the part before it."""
    muxer = _rounded_part_muxer("h264")
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        muxer.check_flush_part(_video_packet(muxer, 400))
        muxer._part_has_keyframe = keyframe
        muxer._memory_file.write(b"second")
        muxer.check_flush_part(_video_packet(muxer, 820))
        muxer._memory_file.write(b"last")
        muxer.flush(_video_packet(muxer, segment_end), last_part=True)

    parts = [call.args[0] for call in segment.async_add_part.call_args_list]
    assert [(pytest.approx(part.duration), part.data) for part in parts] == expected


@pytest.mark.parametrize(
    ("packets", "expected"),
    [
        # A part of its own would show as 0.000 at the first packet
        pytest.param((850, 900), [(0.85, b"first"), (0.05, b"second")], id="at-end"),
        pytest.param((900,), [(0.85, b"first"), (0.05, b"second")], id="after-end"),
    ],
)
def test_fragment_at_rounded_part_end(
    packets: tuple[int, ...], expected: list[tuple[float, bytes]]
) -> None:
    """Test a fragment that ends by the rounded up end of the part before it."""
    muxer = _rounded_part_muxer("h264")
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        muxer.check_flush_part(_video_packet(muxer, 800))
        muxer._part_has_keyframe = True
        muxer._memory_file.write(b"second")
        for dts in packets:
            muxer.check_flush_part(_video_packet(muxer, dts))

    parts = [call.args[0] for call in segment.async_add_part.call_args_list]
    assert [(pytest.approx(part.duration), part.data) for part in parts] == expected
    assert [part.has_keyframe for part in parts] == [False, True]


@pytest.mark.parametrize(
    ("segment_end", "expected"),
    [
        # The rounded up end of the first part is at 57374.99999999999
        pytest.param(57375, [(0.6375, b"firstlast")], id="float-remainder"),
        pytest.param(57419, [(0.6375, b"firstlast")], id="shown-as-zero"),
        pytest.param(57465, [(0.6375, b"first"), (0.001, b"last")], id="shown"),
    ],
)
def test_last_part_shown_as_zero(
    segment_end: int, expected: list[tuple[float, bytes]]
) -> None:
    """Test a last part too short for the playlist's three decimals."""
    muxer = _rounded_part_muxer("h264", part_target_duration=0.75)
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        muxer.check_flush_part(_video_packet(muxer, 54000, time_base=90000))
        muxer._memory_file.write(b"last")
        muxer.flush(_video_packet(muxer, segment_end, time_base=90000), last_part=True)

    parts = [call.args[0] for call in segment.async_add_part.call_args_list]
    assert [
        (pytest.approx(part.duration, abs=5e-4), part.data) for part in parts
    ] == expected
    assert sum(part.duration for part in parts) == pytest.approx(segment_end / 90000)


@pytest.mark.parametrize("close_error", [None, av.ArgumentError(22, "close")])
def test_close_outputs_rounded_part(close_error: av.FFmpegError | None) -> None:
    """Test a part held for its rounded up end is not lost when the stream ends."""
    muxer = _rounded_part_muxer("h264")
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        muxer.check_flush_part(_video_packet(muxer, 800))
        muxer._av_output.close.side_effect = close_error
        with (
            pytest.raises(StreamWorkerError),
            closing_stream_worker(MagicMock(), muxer),
        ):
            raise StreamWorkerError("Worker failed")

    (call,) = segment.async_add_part.call_args_list
    assert call.args[0].duration == pytest.approx(0.8)
    assert call.args[0].data == b"first"
    assert call.args[1] == 0


def test_rounded_part_is_output_at_its_end() -> None:
    """Test a part that is rounded up waits for the packet at its end."""
    muxer = _rounded_part_muxer("h264")
    with patch.object(
        muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
    ):
        muxer.reset(0)
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        muxer.check_flush_part(_video_packet(muxer, 800))
        muxer.check_flush_part(_video_packet(muxer, 840))
        segment.async_add_part.assert_not_called()
        muxer.check_flush_part(_video_packet(muxer, 850))
        segment.async_add_part.assert_called_once()
        muxer.check_flush_part(_video_packet(muxer, 900))
        # A part that is not rounded up does not wait
        muxer._memory_file.write(b"second")
        muxer.check_flush_part(_video_packet(muxer, 1750))

    parts = [call.args for call in segment.async_add_part.call_args_list]
    assert [
        (pytest.approx(part.duration), part.data, segment_duration)
        for part, segment_duration in parts
    ] == [(0.85, b"first", 0), (0.9, b"second", 0)]


def test_init_change_after_rounded_part() -> None:
    """Test an init change before the rounded up end of the previous part."""
    muxer = _rounded_part_muxer("hevc")
    with (
        patch.object(
            muxer, "make_new_av", return_value=(MagicMock(), MagicMock(), None)
        ),
        patch.object(muxer, "_parameter_sets_changed", return_value=True),
    ):
        muxer.reset(0)
        muxer._first_keyframe = False
        segment = muxer._segment = MagicMock()
        muxer._memory_file.write(b"first")
        # 0.8 s is rounded up to 0.85 of the part target duration
        muxer.check_flush_part(_video_packet(muxer, 800))
        muxer._memory_file.write(b"last")
        muxer.mux_packet(_video_packet(muxer, 820, is_keyframe=True))

    (call,) = segment.async_add_part.call_args_list
    assert call.args[0].duration == pytest.approx(0.82)
    assert call.args[0].data == b"firstlast"
    assert call.args[1] == 0.82
    assert segment.cut_short


def test_hevc_parameter_set_id_truncated() -> None:
    """Test a NAL unit that ends before its ID."""
    sps = hevc_nal_unit(33, SPS_ONE_LAYER + GENERAL_PTL + UE_5)
    with pytest.raises(ValueError):
        hevc_parameter_set_id(33, sps[:12])
    # Ends before the sub-layer flags
    sps = bytes([33 << 1, 1]) + int(SPS_THREE_SUB_LAYERS + GENERAL_PTL, 2).to_bytes(13)
    with pytest.raises(ValueError):
        hevc_parameter_set_id(33, sps)
    with pytest.raises(ValueError):
        hevc_parameter_set_id(34, bytes([34 << 1, 1, 0x00]))
    with pytest.raises(ValueError):
        hevc_parameter_set_id(32, bytes([32 << 1, 1]))


def test_hevc_parameter_sets() -> None:
    """Test the parameter sets ahead of the first slice, by NAL type and ID."""
    aud = bytes([35 << 1, 1, 0x50])
    vps = hevc_nal_unit(32, "0000" + "1" * 12)
    sps = hevc_nal_unit(33, SPS_ONE_LAYER + GENERAL_PTL + UE_0)
    pps_0 = hevc_nal_unit(34, UE_0 + UE_0)
    pps_1 = hevc_nal_unit(34, UE_1 + UE_0)
    idr = bytes([19 << 1, 1, 0xAF])
    # A NAL unit after a slice is not a parameter set of this access unit
    late_sps = hevc_nal_unit(33, SPS_ONE_LAYER + GENERAL_PTL + UE_1)

    access_unit = b"".join(
        b"\x00\x00\x00\x01" + nal_unit
        for nal_unit in (aud, vps, sps, pps_0, pps_1, idr, late_sps)
    )
    assert hevc_parameter_sets(access_unit) == {
        (32, 0): vps,
        (33, 0): sps,
        (34, 0): pps_0,
        (34, 1): pps_1,
    }
    # Extradata has no slice; 3-byte start codes; a set whose ID does not parse
    assert hevc_parameter_sets(
        b"\x00\x00\x01" + sps + b"\x00\x00\x01" + pps_0 + b"\x00\x00\x01" + sps[:12]
    ) == {(33, 0): sps, (34, 0): pps_0}
    assert hevc_parameter_sets(b"\x00\x00\x01" + idr) == {}


async def test_stream_state_stream_id(hass: HomeAssistant) -> None:
    """Test that a new stream_id is used only once a segment carries the current one."""
    stream_state = StreamState(hass, dict, Diagnostics())
    # A restart before the first segment
    stream_state.discontinuity()
    assert stream_state.use_stream_id() == 0
    # A parameter set change, then a restart before a segment carries it
    stream_state.next_stream_id()
    stream_state.discontinuity()
    assert stream_state.use_stream_id() == 1
    # A restart after a segment carries it
    stream_state.discontinuity()
    assert stream_state.use_stream_id() == 2
