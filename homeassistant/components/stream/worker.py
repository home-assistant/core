"""Provides the worker thread needed for processing streams."""

from collections import defaultdict, deque
from collections.abc import Callable, Generator, Iterator, Mapping
import contextlib
from dataclasses import fields
import datetime as dt
from io import SEEK_END, BytesIO
from itertools import takewhile
import logging
import math
from threading import Event
from typing import Any, NamedTuple, Self, cast, override

import av
import av.audio
from av.codec.codec import UnknownCodecError  # pylint: disable=no-name-in-module
import av.container
from av.container import InputContainer
from av.rational import AVRational  # pylint: disable=no-name-in-module
import av.stream

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import redact_credentials
from .const import (
    AUDIO_CODECS,
    HLS_PROVIDER,
    MAX_MISSING_DTS,
    MAX_TIMESTAMP_GAP,
    PACKETS_TO_WAIT_FOR_AUDIO,
    SEGMENT_CONTAINER_FORMAT,
    SOURCE_TIMEOUT,
    StreamClientError,
)
from .core import (
    STREAM_SETTINGS_NON_LL_HLS,
    KeyFrameConverter,
    Part,
    Segment,
    StreamOutput,
    StreamSettings,
)
from .diagnostics import Diagnostics
from .exceptions import StreamEndedError, StreamWorkerError
from .fmp4utils import read_init
from .hls import HlsStreamOutput

_LOGGER = logging.getLogger(__name__)
NEGATIVE_INF = -math.inf


def redact_av_error_string(err: av.FFmpegError) -> str:
    """Return an error string with credentials redacted from the url."""
    parts = [err.strerror or ""]
    if err.filename:
        parts.append(redact_credentials(err.filename))
    return ", ".join(parts)


def is_annexb(data: bytes) -> bool:
    """Return True if data starts with an Annex B start code."""
    return data[:3] == b"\x00\x00\x01" or data[:4] == b"\x00\x00\x00\x01"


def hevc_parameter_set_id(nal_type: int, nal_unit: bytes) -> int:
    """Return the ID of a VPS (32), SPS (33) or PPS (34) NAL unit.

    For a slice of a keyframe, return the ID of the PPS it uses.
    Raises ValueError if the NAL unit is too short to hold its ID.
    """
    # RBSP after the 2-byte NAL unit header, emulation prevention bytes removed
    rbsp = nal_unit[2:].replace(b"\x00\x00\x03", b"\x00\x00")
    bits = "".join(f"{byte:08b}" for byte in rbsp)
    if nal_type == 32:
        # vps_video_parameter_set_id u(4)
        if len(bits) < 4:
            raise ValueError("VPS too short")
        return int(bits[:4], 2)
    # A keyframe's slice has two flags ahead of slice_pic_parameter_set_id
    pos = 2 if nal_type < 32 else 0
    if nal_type == 33:
        # sps_video_parameter_set_id u(4), sps_max_sub_layers_minus1 u(3),
        # sps_temporal_id_nesting_flag u(1), then profile_tier_level():
        # general profile 88 bits, general_level_idc 8 bits
        max_sub_layers_minus1 = int(bits[4:7], 2)
        pos = 8 + 88 + 8
        # Sub-layer present flags, 2 bits each, padded to 8 sub-layers
        flags = bits[pos : pos + 2 * max_sub_layers_minus1]
        if len(flags) < 2 * max_sub_layers_minus1:
            raise ValueError("SPS too short")
        pos += 16 if max_sub_layers_minus1 else 0
        for i in range(max_sub_layers_minus1):
            pos += (88 if flags[2 * i] == "1" else 0) + (
                8 if flags[2 * i + 1] == "1" else 0
            )
    # sps_seq_parameter_set_id or pps_pic_parameter_set_id, unsigned Exp-Golomb
    leading_zeros = bits.index("1", pos) - pos
    code = bits[pos + leading_zeros : pos + 2 * leading_zeros + 1]
    if len(code) < leading_zeros + 1:
        raise ValueError("Parameter set ID truncated")
    return int(code, 2) - 1


def hevc_parameter_sets(data: bytes) -> dict[tuple[int, int], bytes]:
    """Return the VPS, SPS and PPS NAL units ahead of the first slice.

    The data is Annex B: an access unit or extradata. Keys are (NAL type,
    parameter set ID); a NAL unit whose ID does not parse is left out.
    """
    parameter_sets: dict[tuple[int, int], bytes] = {}
    start = data.find(b"\x00\x00\x01")
    while 0 <= start < len(data) - 3:
        start += 3
        # Parameter sets precede the first slice (VCL NAL unit types 0-31)
        if (nal_type := (data[start] >> 1) & 0x3F) < 32:
            break
        end = data.find(b"\x00\x00\x01", start)
        if nal_type in (32, 33, 34):
            # A NAL unit never ends in a zero byte; those belong to a start code
            nal_unit = data[start : end if end >= 0 else None].rstrip(b"\x00")
            try:
                parameter_set_id = hevc_parameter_set_id(nal_type, nal_unit)
            except ValueError:
                pass
            else:
                parameter_sets[nal_type, parameter_set_id] = nal_unit
        start = end
    return parameter_sets


def hevc_slice_pps_id(keyframe: bytes) -> int | None:
    """Return the ID of the PPS the first slice of a keyframe uses."""
    start = keyframe.find(b"\x00\x00\x01") + 3
    while 3 <= start < len(keyframe):
        if (nal_type := (keyframe[start] >> 1) & 0x3F) < 32:
            try:
                # The header, the flags and the ID take at most 5 bytes
                return hevc_parameter_set_id(nal_type, keyframe[start : start + 5])
            except ValueError:
                return None
        start = keyframe.find(b"\x00\x00\x01", start) + 3
    return None


class VideoFormat(NamedTuple):
    """Picture size and sample aspect ratio of a video stream."""

    width: int
    height: int
    # 0/1 if unknown
    sample_aspect_ratio: AVRational


def hevc_keyframe_format(extradata: bytes, keyframe: bytes) -> VideoFormat:
    """Return the format of the picture a keyframe decodes to with extradata.

    The format comes from the SPS the keyframe uses, which need not be the
    first SPS in extradata. Raises av.FFmpegError or ValueError if no
    picture decodes.
    """
    decoder = av.CodecContext.create("hevc", "r")
    decoder.extradata = extradata
    decoder.open()
    if not [*decoder.decode(av.Packet(keyframe)), *decoder.decode(None)]:
        raise ValueError("No picture decoded")
    return VideoFormat(decoder.width, decoder.height, decoder.sample_aspect_ratio)


class StreamState:
    """Responsible for trakcing output and playback state for a stream.

    Holds state used for playback to interpret a decoded stream. A source stream
    may be reset (e.g. reconnecting to an rtsp stream) and this object tracks
    the state to inform the player.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        outputs_callback: Callable[[], Mapping[str, StreamOutput]],
        diagnostics: Diagnostics,
    ) -> None:
        """Initialize StreamState."""
        self._stream_id: int = 0
        # Whether a segment carries the current stream_id
        self._stream_id_used = False
        self.hass = hass
        self._outputs_callback: Callable[[], Mapping[str, StreamOutput]] = (
            outputs_callback
        )
        # sequence gets incremented before the first segment so the first segment
        # has a sequence number of 0.
        self._sequence = -1
        self._diagnostics = diagnostics

    @property
    def sequence(self) -> int:
        """Return the current sequence for the latest segment."""
        return self._sequence

    def next_sequence(self) -> int:
        """Increment the sequence number."""
        self._sequence += 1
        return self._sequence

    def next_stream_id(self) -> None:
        """Start a discontinuity for segments that need a new init.

        A stream_id no segment carries is kept, so the discontinuity sequence
        numbers in the playlist stay consecutive.
        """
        if self._stream_id_used:
            self._stream_id += 1
            self._stream_id_used = False

    @property
    def stream_id(self) -> int:
        """Return the readonly stream_id attribute."""
        return self._stream_id

    def use_stream_id(self) -> int:
        """Return the stream_id for a new segment."""
        self._stream_id_used = True
        return self._stream_id

    def discontinuity(self) -> None:
        """Mark the stream as having been restarted."""
        # Preserving sequence and stream_id here keep the HLS playlist logic
        # simple to check for discontinuity at output time, and to determine
        # the discontinuity sequence number.
        self.next_stream_id()
        # Call discontinuity to fix incomplete segment in HLS output
        if hls_output := self._outputs_callback().get(HLS_PROVIDER):
            cast(HlsStreamOutput, hls_output).discontinuity()

    @property
    def outputs(self) -> list[StreamOutput]:
        """Return the active stream outputs."""
        return list(self._outputs_callback().values())

    @property
    def diagnostics(self) -> Diagnostics:
        """Return diagnostics object."""
        return self._diagnostics


class StreamMuxer:
    """StreamMuxer re-packages video/audio packets for output."""

    _segment_start_dts: int
    _memory_file: BytesIO
    _av_output: av.container.OutputContainer
    _output_video_stream: av.VideoStream
    _output_audio_stream: av.audio.AudioStream | None
    _segment: Segment | None
    # the following 2 member variables are used for Part formation
    _memory_file_pos: int
    _part_start_dts: float
    # A part that is rounded up to an end the stream has not reached yet
    _held_part: Part | None
    _held_part_media_duration: float

    def __init__(
        self,
        hass: HomeAssistant,
        video_stream: av.VideoStream,
        audio_stream: av.audio.AudioStream | None,
        audio_bsf: str | None,
        stream_state: StreamState,
        stream_settings: StreamSettings,
    ) -> None:
        """Initialize StreamMuxer."""
        self._hass = hass
        self._input_video_stream = video_stream
        self._input_audio_stream = audio_stream
        self._audio_bsf = audio_bsf
        self._audio_bsf_context: av.BitStreamFilterContext | None = None
        self._part_has_keyframe = False
        self._stream_settings = stream_settings
        self._stream_state = stream_state
        self._start_time = dt_util.utcnow()
        # The mov muxer drops in-band parameter sets from hvc1 samples when the
        # extradata is Annex B, so a keyframe that changes them needs a new init.
        extradata = video_stream.codec_context.extradata or b""
        self._follow_parameter_sets = video_stream.name == "hevc" and is_annexb(
            extradata
        )
        # The parameter sets of the current init; a keyframe may repeat only some of them
        self._parameter_sets = (
            hevc_parameter_sets(extradata) if self._follow_parameter_sets else {}
        )
        # The PPS the last keyframe used
        self._pps_id: int | None = None
        self._first_keyframe = True
        self._video_extradata: bytes | None = None
        self._video_format = VideoFormat(0, 0, AVRational(0, 1))
        self._new_init = False
        self._output_ts_offset: int | None = None
        self._video_dts_shift = 0
        self._audio_start_dts: float = -math.inf

    @staticmethod
    def _add_stream_from_template(
        container: av.container.OutputContainer,
        template: av.stream.Stream,
    ) -> av.stream.Stream:
        """Add a stream to the output container from a template.

        Decoder-only codecs (e.g., libdav1d for AV1) have no matching
        encoder, causing add_stream_from_template to fail. Retrying with
        opaque=True bypasses the encoder lookup and copies codec parameters
        directly from the template, which is sufficient for remuxing.
        """
        try:
            return container.add_stream_from_template(template)
        except UnknownCodecError:
            return container.add_stream_from_template(template, opaque=True)

    def make_new_av(
        self,
        memory_file: BytesIO,
        sequence: int,
        input_vstream: av.VideoStream,
        input_astream: av.audio.AudioStream | None,
    ) -> tuple[
        av.container.OutputContainer,
        av.VideoStream,
        av.audio.AudioStream | None,
    ]:
        """Make a new av OutputContainer and add output streams."""
        container_options: dict[str, str] = {
            # Removed skip_sidx - see:
            # https://github.com/home-assistant/core/pull/39970
            # "cmaf" flag replaces several of the movflags used,
            # but too recent to use for now
            "movflags": (
                "frag_custom+empty_moov+default_base_moof"
                "+frag_discont+negative_cts_offsets"
                "+skip_trailer+delay_moov"
            ),
            # Sometimes the first segment begins with negative timestamps,
            # and this setting just
            # adjusts the timestamps in the output from that segment to start
            # from 0. Helps from having to make some adjustments
            # in test_durations
            "avoid_negative_ts": "make_non_negative",
            # A segment-local shift would break timestamp continuity between
            # segments, so the shift of the first segment applies to all of them
            **(
                {"output_ts_offset": f"{self._output_ts_offset}us"}
                if self._output_ts_offset
                else {}
            ),
            "fragment_index": str(sequence + 1),
            "video_track_timescale": str(int(1 / input_vstream.time_base)),
            # Only do extra fragmenting if we are using ll_hls
            # Let ffmpeg do the work using frag_duration
            # Fragment durations may exceed the 15% allowed variance but it seems ok
            **(
                {
                    "movflags": (
                        "empty_moov+default_base_moof"
                        "+frag_discont"
                        "+negative_cts_offsets"
                        "+skip_trailer+delay_moov"
                    ),
                    # Create a fragment every TARGET_PART_DURATION. The data from
                    # each fragment is stored in a "Part" that can be combined with
                    # the data from all the other "Part"s, plus an init section,
                    # to reconstitute the data in a "Segment".
                    #
                    # The LL-HLS spec allows for a fragment's duration to be within
                    # the range [0.85x,1.0x] of the part target duration. We use the
                    # frag_duration option to tell ffmpeg to try to cut the
                    # fragments when they reach frag_duration. However,
                    # the resulting fragments can have variability in their
                    # durations and can end up being too short or too long. With a
                    # video track with no audio, the discrete nature of frames means
                    # that the frame at the end of a fragment will sometimes extend
                    # slightly beyond the desired frag_duration.
                    #
                    # If there are two tracks, as in the case of a video feed with
                    # audio, there is an added wrinkle as the fragment cut seems to
                    # be done on the first track that crosses the desired threshold,
                    # and cutting on the audio track may also result in a shorter
                    # video fragment than desired.
                    #
                    # Given this, our approach is to give ffmpeg a frag_duration
                    # somewhere in the middle of the range, hoping that the parts
                    # stay pretty well bounded, and we adjust the part durations
                    # a bit in the hls metadata so that everything "looks" ok.
                    "frag_duration": str(
                        int(self._stream_settings.part_target_duration * 9e5)
                    ),
                }
                if self._stream_settings.ll_hls
                else {}
            ),
        }
        container = av.open(
            memory_file,
            mode="w",
            format=SEGMENT_CONTAINER_FORMAT,
            container_options=container_options,
        )
        output_vstream = cast(
            av.VideoStream,
            self._add_stream_from_template(container, input_vstream),
        )
        # Check if audio is requested
        output_astream = None
        if input_astream:
            if self._audio_bsf:
                self._audio_bsf_context = av.BitStreamFilterContext(
                    self._audio_bsf, input_astream
                )
            output_astream = cast(
                av.audio.AudioStream,
                self._add_stream_from_template(container, input_astream),
            )
        return container, output_vstream, output_astream

    def reset(self, video_dts: int, video_dts_shift: int = 0) -> None:
        """Initialize a new stream segment.

        video_dts_shift is the PTS - DTS of the segment's first video frame.
        """
        if self._output_ts_offset is None:
            # Rounded up, so the first segment needs no further shift
            self._output_ts_offset = max(
                0,
                math.ceil(-video_dts * self._input_video_stream.time_base * 1_000_000),
            )
            if self._input_audio_stream:
                # Audio that the offset leaves negative would shift the first
                # segment again
                self._audio_start_dts = math.ceil(
                    -self._output_ts_offset
                    / (self._input_audio_stream.time_base * 1_000_000)
                )
        self._video_dts_shift = video_dts_shift
        self._part_start_dts = self._segment_start_dts = video_dts
        self._held_part = None
        self._segment = None
        self._memory_file = BytesIO()
        self._memory_file_pos = 0
        (
            self._av_output,
            self._output_video_stream,
            self._output_audio_stream,
        ) = self.make_new_av(
            memory_file=self._memory_file,
            sequence=self._stream_state.next_sequence(),
            input_vstream=self._input_video_stream,
            input_astream=self._input_audio_stream,
        )
        if self._input_video_stream.name == "hevc":
            self._output_video_stream.codec_context.codec_tag = "hvc1"
            if self._video_extradata:
                self._set_video_parameters()

    def _set_video_parameters(self) -> None:
        """Give the output video stream the current parameter sets and format."""
        codec_context = self._output_video_stream.codec_context
        codec_context.extradata = self._video_extradata
        codec_context.width = self._video_format.width
        codec_context.height = self._video_format.height
        codec_context.sample_aspect_ratio = self._video_format.sample_aspect_ratio

    def _parameter_sets_changed(self, packet: av.Packet) -> bool:
        """Return True if a keyframe needs an init with other parameter sets.

        It carries sets the init lacks, or it switches to known sets of another
        picture format.
        """
        if not self._follow_parameter_sets:
            return False
        keyframe = bytes(packet)
        parameter_sets = self._parameter_sets | hevc_parameter_sets(keyframe)
        known = parameter_sets == self._parameter_sets
        pps_id = hevc_slice_pps_id(keyframe)
        if known and self._pps_id in (None, pps_id):
            self._pps_id = pps_id
            return False
        # VPS, SPS, PPS, each in ID order
        extradata = b"".join(
            b"\x00\x00\x00\x01" + parameter_sets[key] for key in sorted(parameter_sets)
        )
        try:
            video_format = hevc_keyframe_format(extradata, keyframe)
        except (av.FFmpegError, ValueError) as err:
            # A codec context error carries no URL to redact
            _LOGGER.debug("Ignoring video parameter sets that do not decode: %s", err)
            return False
        self._pps_id = pps_id
        if known and video_format == self._video_format:
            return False
        self._parameter_sets = parameter_sets
        self._video_extradata = extradata
        self._video_format = video_format
        _LOGGER.debug("Video parameter sets changed: %s", video_format)
        return True

    def mux_packet(self, packet: av.Packet) -> None:
        """Mux a packet to the appropriate output stream."""

        # Check for end of segment
        if packet.stream == self._input_video_stream:
            new_init = packet.is_keyframe and self._parameter_sets_changed(packet)
            if new_init and self._first_keyframe:
                # Nothing is muxed yet: the current output takes the new sets
                self._set_video_parameters()
                new_init = False
            self._first_keyframe = False
            if (
                packet.is_keyframe
                and packet.dts is not None
                and (
                    new_init
                    or (packet.dts - self._segment_start_dts) * packet.time_base
                    >= self._stream_settings.min_segment_duration
                )
            ):
                # Flush segment (also flushes the stub part segment)
                self.flush(packet, last_part=True)
                if new_init:
                    self._stream_state.next_stream_id()
                    self._new_init = True

            # Mux the packet
            packet.stream = self._output_video_stream
            self._av_output.mux(packet)
            self.check_flush_part(packet)
            self._part_has_keyframe |= packet.is_keyframe

        elif packet.stream == self._input_audio_stream:
            assert self._output_audio_stream
            if packet.dts is not None and packet.dts < self._audio_start_dts:
                return
            if self._audio_bsf_context:
                for audio_packet in self._audio_bsf_context.filter(packet):
                    audio_packet.stream = self._output_audio_stream
                    self._av_output.mux(audio_packet)
                return
            packet.stream = self._output_audio_stream
            self._av_output.mux(packet)

    def create_segment(self) -> None:
        """Create a segment when the moov is ready."""
        self._segment = Segment(
            sequence=self._stream_state.sequence,
            stream_id=self._stream_state.use_stream_id(),
            init=read_init(self._memory_file),
            # Fetch the latest StreamOutputs, which may have changed since the
            # worker started.
            _stream_outputs=self._stream_state.outputs,
            start_time=self._start_time,
            new_init=self._new_init,
            video_dts_shift=self._video_dts_shift,
        )
        self._new_init = False
        self._memory_file_pos = self._memory_file.tell()
        self._memory_file.seek(0, SEEK_END)

    def check_flush_part(self, packet: av.Packet) -> None:
        """Check for and mark a part segment boundary and record its duration."""
        if self._held_part:
            assert packet.dts is not None
            # In the playlist's three decimals
            past_end = round(
                float((packet.dts - self._part_start_dts) * packet.time_base), 3
            )
            if past_end >= 0:
                self._output_part(self._held_part)
                self._held_part = None
            if past_end <= 0:
                # A fragment that ends by now goes into the next part
                return
        if self._memory_file_pos == self._memory_file.tell():
            return
        if self._segment is None:
            # We have our first non-zero byte position. This means the init has just
            # been written. Create a Segment and put it to the queue of each output.
            self.create_segment()
            # When using delay_moov, the moov is not written until a moof is also ready
            # Flush the moof
            self.flush(packet, last_part=False)
        else:  # These are the ends of the part segments
            self.flush(packet, last_part=False)

    def _output_part(self, part: Part, segment_duration: float = 0) -> None:
        """Add a part to the segment, with the segment's duration for the last part."""
        assert self._segment
        self._hass.loop.call_soon_threadsafe(
            self._segment.async_add_part, part, segment_duration
        )

    def flush(self, packet: av.Packet, last_part: bool) -> None:
        """Output a part from the most recent bytes in the memory_file.

        If last_part is True, also close the segment, give it a duration,
        and clean up the av_output and memory_file.
        There are two different ways to enter this function, and when
        last_part is True, packet has not yet been muxed, while when
        last_part is False, the packet has already been muxed. However,
        in both cases, packet is the next packet and is not included in
        the Part.
        This function writes the duration metadata for the Part and
        for the Segment. However, as the fragmentation done by ffmpeg
        may result in fragment durations which fall outside the
        [0.85x,1.0x] tolerance band allowed by LL-HLS, we need to fudge
        some durations a bit by reporting them as being within that
        range.
        A Part that is rounded up is held until the stream reaches its
        rounded end. If the segment ends first, or too soon after it for a
        Part of its own, the Part becomes one with the last Part, so the
        Parts end where the segment ends. If the stream ends first, the
        Part gets its real duration.
        Note that repeated adjustments may cause drift between the part
        durations in the metadata and those in the media and result in
        playback issues in some clients.
        """
        # Part durations should not exceed the part target duration
        assert packet.dts is not None
        adjusted_dts = min(
            packet.dts,
            self._part_start_dts
            + self._stream_settings.part_target_duration / packet.time_base,
        )
        if last_part:
            # Closing the av_output will write the remaining buffered data to the
            # memory_file as a new moof/mdat.
            self._av_output.close()
            # With delay_moov, this may be the first time the file pointer has
            # moved, so the segment may not yet have been created
            if not self._segment:
                self.create_segment()
        elif not self._part_has_keyframe:
            # Parts which are not the last part or an independent part should
            # not have durations below 0.85 of the part target duration.
            adjusted_dts = max(
                adjusted_dts,
                self._part_start_dts
                + 0.85 * self._stream_settings.part_target_duration / packet.time_base,
            )
        # Undo dts adjustments if we don't have ll_hls
        if not self._stream_settings.ll_hls:
            adjusted_dts = packet.dts
        assert self._segment
        if last_part:
            self._segment.cut_short = (
                packet.dts - self._segment_start_dts
            ) * packet.time_base < self._stream_settings.min_segment_duration
        self._memory_file.seek(self._memory_file_pos)
        part = Part(
            duration=float((adjusted_dts - self._part_start_dts) * packet.time_base),
            has_keyframe=self._part_has_keyframe,
            data=self._memory_file.read(),
        )
        if last_part:
            if held_part := self._held_part:
                # The playlist shows a duration with three decimals
                if round(part.duration, 3) <= 0:
                    part.duration += held_part.duration
                    part.data = held_part.data + part.data
                else:
                    self._output_part(held_part)
            segment_duration = float(
                (adjusted_dts - self._segment_start_dts) * packet.time_base
            )
            self._output_part(part, segment_duration)
            # If we've written the last part, we can close the memory_file.
            self._memory_file.close()  # We don't need the BytesIO object anymore
            self._start_time += dt.timedelta(seconds=segment_duration)
            # Reinitialize
            self.reset(packet.dts, 0 if packet.pts is None else packet.pts - packet.dts)
        else:
            # For the last part, these will get set again elsewhere so we can skip
            # setting them here.
            self._memory_file_pos = self._memory_file.tell()
            if adjusted_dts > packet.dts:
                self._held_part = part
                self._held_part_media_duration = float(
                    (packet.dts - self._part_start_dts) * packet.time_base
                )
            else:
                self._output_part(part)
            self._part_start_dts = adjusted_dts
        self._part_has_keyframe = False

    def close(self) -> None:
        """Close stream buffer."""
        try:
            self._av_output.close()
        finally:
            self._memory_file.close()
            if self._held_part:
                # The stream ended before the rounded end
                self._held_part.duration = self._held_part_media_duration
                self._output_part(self._held_part)
                self._held_part = None


@contextlib.contextmanager
def closing_stream_worker(
    container: InputContainer, muxer: StreamMuxer
) -> Generator[None]:
    """Close worker resources without masking an active error."""
    try:
        yield
    except BaseException:
        with contextlib.suppress(av.FFmpegError):
            muxer.close()
        with contextlib.suppress(av.FFmpegError):
            container.close()
        raise
    else:
        with contextlib.closing(container), contextlib.closing(muxer):
            pass


class PeekIterator(Iterator[av.Packet]):
    """An Iterator that may allow multiple passes.

    This may be consumed like a normal Iterator, however also supports a
    peek() method that buffers consumed items from the iterator.
    """

    def __init__(self, iterator: Iterator[av.Packet]) -> None:
        """Initialize PeekIterator."""
        self._iterator = iterator
        self._buffer: deque[av.Packet] = deque()
        # A pointer to either _iterator or _buffer
        self._next = self._iterator.__next__

    @override
    def __iter__(self) -> Self:
        """Return an iterator."""
        return self

    @override
    def __next__(self) -> av.Packet:
        """Return and consume the next item available."""
        return self._next()

    def _pop_buffer(self) -> av.Packet:
        """Consume items from the buffer until exhausted."""
        if self._buffer:
            return self._buffer.popleft()
        # The buffer is empty, so change to consume from the iterator
        self._next = self._iterator.__next__
        return self._next()

    def peek(self) -> Generator[av.Packet]:
        """Return items without consuming from the iterator."""
        # Items consumed are added to a buffer for future calls to __next__
        # or peek. First iterate over the buffer from previous calls to peek.
        self._next = self._pop_buffer
        yield from self._buffer
        for packet in self._iterator:
            self._buffer.append(packet)
            yield packet


def repair_initial_missing_dts(packets: PeekIterator) -> None:
    """Repair a missing DTS on the initial video keyframe."""
    buffered_packets = packets.peek()
    first_video_packet = next(
        (packet for packet in buffered_packets if packet.stream.type == "video"), None
    )
    if (
        first_video_packet is None
        or not first_video_packet.is_keyframe
        or first_video_packet.dts is not None
    ):
        return

    next_video_packet = next(
        (packet for packet in buffered_packets if packet.stream.type == "video"), None
    )
    if next_video_packet is None or next_video_packet.dts is None:
        return

    first_video_packet.dts = next_video_packet.dts - (next_video_packet.duration or 1)


class TimestampValidator:
    """Validate ordering of timestamps for packets in a stream."""

    def __init__(self, inv_video_time_base: int, inv_audio_time_base: int) -> None:
        """Initialize the TimestampValidator."""
        # Decompression timestamp of last packet in each stream
        self._last_dts: dict[av.stream.Stream, int | float] = defaultdict(
            lambda: NEGATIVE_INF
        )
        # Number of consecutive missing decompression timestamps
        self._missing_dts = 0
        # For the bounds, just use the larger of the two values. If the error
        # is not flagged by one stream, it should just get flagged by the other
        # stream. Either value should result in a value which is much less than
        # a 32 bit INT_MAX, which helps avoid the assertion error from FFmpeg.
        self._max_dts_gap = MAX_TIMESTAMP_GAP * max(
            inv_video_time_base, inv_audio_time_base
        )

    def is_valid(self, packet: av.Packet) -> bool:
        """Validate the packet timestamp based on ordering within the stream."""
        # Discard packets missing DTS. Terminate if too many are missing.
        if packet.dts is None:
            if self._missing_dts >= MAX_MISSING_DTS:
                raise StreamWorkerError(
                    f"No dts in {MAX_MISSING_DTS + 1} consecutive packets"
                )
            self._missing_dts += 1
            return False
        self._missing_dts = 0
        # Discard when dts is not monotonic. Terminate if gap is too wide.
        prev_dts = self._last_dts[packet.stream]
        if abs(prev_dts - packet.dts) > self._max_dts_gap and prev_dts != NEGATIVE_INF:
            raise StreamWorkerError(
                f"Timestamp discontinuity detected: last dts = {prev_dts}, dts ="
                f" {packet.dts}"
            )
        if packet.dts <= prev_dts:
            return False
        self._last_dts[packet.stream] = packet.dts
        return True


def is_keyframe(packet: av.Packet) -> Any:
    """Return true if the packet is a keyframe."""
    return packet.is_keyframe


def get_audio_bitstream_filter(
    packets: Iterator[av.Packet], audio_stream: Any
) -> str | None:
    """Return the aac_adtstoasc bitstream filter if ADTS AAC is detected."""
    if not audio_stream:
        return None
    for count, packet in enumerate(packets):
        if count >= PACKETS_TO_WAIT_FOR_AUDIO:
            # Some streams declare an audio stream and never send any packets
            _LOGGER.warning("Audio stream not found")
            break
        if packet.stream == audio_stream:
            # detect ADTS AAC and disable audio
            if audio_stream.codec.name == "aac" and packet.size > 2:
                with memoryview(packet) as packet_view:
                    if packet_view[0] == 0xFF and packet_view[1] & 0xF0 == 0xF0:
                        _LOGGER.debug(
                            "ADTS AAC detected. Adding aac_adtstoaac bitstream filter"
                        )
                        return "aac_adtstoasc"
            break
    return None


def try_open_stream(
    source: str,
    pyav_options: dict[str, str],
) -> InputContainer:
    """Try to open a stream.

    Will raise StreamOpenClientError if an http client error is encountered.
    """

    try:
        return av.open(source, options=pyav_options, timeout=SOURCE_TIMEOUT)
    except av.HTTPBadRequestError as err:
        raise StreamWorkerError(
            f"Bad Request Error opening stream ({redact_av_error_string(err)})",
            error_code=StreamClientError.BadRequest,
        ) from err

    except av.HTTPUnauthorizedError as err:
        raise StreamWorkerError(
            f"Unauthorized error opening stream ({redact_av_error_string(err)})",
            error_code=StreamClientError.Unauthorized,
        ) from err

    except av.HTTPForbiddenError as err:
        raise StreamWorkerError(
            f"Forbidden error opening stream ({redact_av_error_string(err)})",
            error_code=StreamClientError.Forbidden,
        ) from err

    except av.HTTPNotFoundError as err:
        raise StreamWorkerError(
            f"Not Found error opening stream ({redact_av_error_string(err)})",
            error_code=StreamClientError.NotFound,
        ) from err

    except av.FFmpegError as err:
        raise StreamWorkerError(
            f"Error opening stream ({redact_av_error_string(err)})"
        ) from err


def stream_worker(
    source: str,
    pyav_options: dict[str, str],
    stream_settings: StreamSettings,
    stream_state: StreamState,
    keyframe_converter: KeyFrameConverter,
    quit_event: Event,
) -> None:
    """Handle consuming streams."""

    if av.library_versions["libavformat"][0] >= 59 and "stimeout" in pyav_options:
        # the stimeout option was renamed to timeout as of ffmpeg 5.0
        pyav_options["timeout"] = pyav_options["stimeout"]
        del pyav_options["stimeout"]
    if quit_event.is_set():
        return
    container = try_open_stream(source, pyav_options)
    try:
        video_stream = container.streams.video[0]
    except (KeyError, IndexError) as ex:
        raise StreamWorkerError("Stream has no video") from ex
    keyframe_converter.create_codec_context(codec_context=video_stream.codec_context)
    try:
        audio_stream = container.streams.audio[0]
    except KeyError, IndexError:
        audio_stream = None
    if audio_stream and audio_stream.name not in AUDIO_CODECS:
        audio_stream = None
    # Some audio streams do not have a profile and throw errors when remuxing
    if audio_stream and audio_stream.profile is None:
        audio_stream = None
    # Disable ll-hls for hls inputs
    if container.format.name == "hls":
        for field in fields(StreamSettings):
            setattr(
                stream_settings,
                field.name,
                getattr(STREAM_SETTINGS_NON_LL_HLS, field.name),
            )
    stream_state.diagnostics.set_value("container_format", container.format.name)
    stream_state.diagnostics.set_value("video_codec", video_stream.name)
    if audio_stream:
        stream_state.diagnostics.set_value("audio_codec", audio_stream.name)

    dts_validator = TimestampValidator(
        int(1 / video_stream.time_base),
        int(1 / audio_stream.time_base) if audio_stream else 1,
    )
    # The checks below can discard packets indefinitely,
    # so check for a stop on every packet read
    unvalidated_packets = PeekIterator(
        takewhile(
            lambda _: not quit_event.is_set(),
            container.demux((video_stream, audio_stream)),
        )
    )
    container_packets = PeekIterator(
        filter(dts_validator.is_valid, unvalidated_packets)
    )

    def is_video(packet: av.Packet) -> Any:
        """Return true if the packet is for the video stream."""
        return packet.stream.type == "video"

    # Have to work around two problems with RTSP feeds in ffmpeg
    # 1 - first frame has bad pts/dts https://trac.ffmpeg.org/ticket/5018
    # 2 - seeking can be problematic https://trac.ffmpeg.org/ticket/7815
    #
    # Use a peeking iterator to peek into the start of the stream, ensuring
    # everything looks good, then go back to the start when muxing below.
    try:
        repair_initial_missing_dts(unvalidated_packets)
        # Get the required bitstream filter
        audio_bsf = get_audio_bitstream_filter(container_packets.peek(), audio_stream)
        # Advance to the first keyframe for muxing, then rewind so the muxing
        # loop below can consume.
        first_keyframe = next(
            filter(lambda pkt: is_keyframe(pkt) and is_video(pkt), container_packets)
        )
        # Deal with problem #1 above (bad first packet pts/dts) by recalculating
        # using pts/dts from second packet. Use the peek iterator to advance
        # without consuming from container_packets. Skip over the first keyframe
        # then use the duration from the second video packet to adjust dts.
        next_video_packet = next(filter(is_video, container_packets.peek()))
        # Since the is_valid filter has already been applied before the following
        # adjustment, it does not filter out the case where the duration below is
        # 0 and both the first_keyframe and next_video_packet end up with the same
        # dts. Use "or 1" to deal with this.
        assert next_video_packet.dts is not None
        start_dts = next_video_packet.dts - (next_video_packet.duration or 1)
        first_keyframe.dts = first_keyframe.pts = start_dts
    except StreamWorkerError:
        container.close()
        raise
    except StopIteration as ex:
        container.close()
        if quit_event.is_set():
            return
        raise StreamEndedError("Stream ended; no additional packets") from ex
    except av.FFmpegError as ex:
        container.close()
        raise StreamWorkerError(
            "Error demuxing stream while finding first packet"
            f" ({redact_av_error_string(ex)})"
        ) from ex

    muxer = StreamMuxer(
        stream_state.hass,
        video_stream,
        audio_stream,
        audio_bsf,
        stream_state,
        stream_settings,
    )
    muxer.reset(start_dts)

    with closing_stream_worker(container, muxer):
        # Mux the first keyframe, then proceed through the rest of the packets
        try:
            muxer.mux_packet(first_keyframe)
        except av.FFmpegError as ex:
            raise StreamWorkerError(
                f"Error muxing first keyframe ({redact_av_error_string(ex)})"
            ) from ex

        while not quit_event.is_set():
            try:
                packet = next(container_packets)
            except StreamWorkerError:
                raise
            except StopIteration as ex:
                if quit_event.is_set():
                    break
                raise StreamEndedError("Stream ended; no additional packets") from ex
            except av.FFmpegError as ex:
                raise StreamWorkerError(
                    f"Error demuxing stream ({redact_av_error_string(ex)})"
                ) from ex

            try:
                muxer.mux_packet(packet)
            except av.FFmpegError as ex:
                raise StreamWorkerError(
                    f"Error muxing stream ({redact_av_error_string(ex)})"
                ) from ex

            if packet.is_keyframe and is_video(packet):
                keyframe_converter.stash_keyframe_packet(packet)
