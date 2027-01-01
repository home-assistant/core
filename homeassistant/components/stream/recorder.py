"""Provide functionality to record stream."""

from collections import deque
from io import DEFAULT_BUFFER_SIZE, BytesIO
import logging
import math
import os
from typing import TYPE_CHECKING, override

import av
import av.container

from homeassistant.core import HomeAssistant, callback

from .const import (
    RECORDER_CONTAINER_FORMAT,
    RECORDER_PROVIDER,
    SEGMENT_CONTAINER_FORMAT,
)
from .core import PROVIDERS, IdleTimer, Segment, StreamOutput, StreamSettings
from .fmp4utils import read_init, transform_init

if TYPE_CHECKING:
    from homeassistant.components.camera import DynamicStreamSettings

_LOGGER = logging.getLogger(__name__)


@callback
def async_setup_recorder(hass: HomeAssistant) -> None:
    """Only here so Provider Registry works."""


@PROVIDERS.register(RECORDER_PROVIDER)
class RecorderOutput(StreamOutput):
    """Represents the Recorder Output format."""

    def __init__(
        self,
        hass: HomeAssistant,
        idle_timer: IdleTimer,
        stream_settings: StreamSettings,
        dynamic_stream_settings: DynamicStreamSettings,
    ) -> None:
        """Initialize recorder output."""
        super().__init__(hass, idle_timer, stream_settings, dynamic_stream_settings)
        self.video_path: str

    @property
    @override
    def name(self) -> str:
        """Return provider name."""
        return RECORDER_PROVIDER

    def prepend(self, segments: list[Segment]) -> None:
        """Prepend segments to existing list."""
        self._segments.extendleft(reversed(segments))

    @override
    def cleanup(self) -> None:
        """Handle cleanup."""
        self.idle_timer.idle = True
        super().cleanup()

    async def async_record(self) -> None:
        """Handle saving stream."""

        pts_adjuster: dict[str, int | None] = {"video": None, "audio": None}
        last_dts: dict[str, int] = {}
        output: av.container.OutputContainer | None = None
        output_v = None
        output_a = None

        last_stream_id = -1
        # The end of the recording's presentation so far. Note that this is in
        # av.time_base units which seem to be defined inversely to how stream
        # time_bases are defined
        running_duration = 0

        last_sequence = -math.inf

        def write_segment(segment: Segment) -> None:
            """Write a segment to output."""
            # fmt: off
            nonlocal output, output_v, output_a
            nonlocal last_stream_id, running_duration, last_sequence
            # fmt: on
            # Because the stream_worker is in a different
            # thread from the record service, the lookback
            # segments may still overlap with recorder ones
            if segment.sequence <= last_sequence:
                return
            last_sequence = segment.sequence

            # Open segment
            source = av.open(
                BytesIO(segment.init + segment.get_data()),
                "r",
                format=SEGMENT_CONTAINER_FORMAT,
            )
            # Skip this segment if it doesn't have data
            if source.duration is None:
                source.close()
                return
            source_v = source.streams.video[0]
            source_a = (
                source.streams.audio[0] if len(source.streams.audio) > 0 else None
            )

            # Create output on first segment
            if not output:
                container_options: dict[str, str] = {
                    "video_track_timescale": str(int(1 / source_v.time_base)),
                    "movflags": "frag_keyframe+empty_moov+delay_moov",
                    "min_frag_duration": str(self.stream_settings.min_segment_duration),
                }
                output = av.open(
                    self.video_path + ".tmp",
                    "w",
                    format=RECORDER_CONTAINER_FORMAT,
                    container_options=container_options,
                )

            # Add output streams if necessary
            if not output_v:
                output_v = output.add_stream_from_template(source_v)
                if source_v.name == "hevc":
                    output_v.codec_context.codec_tag = "hvc1"
            if source_a and not output_a:
                output_a = output.add_stream_from_template(source_a)

            packets = [packet for packet in source.demux() if packet.pts is not None]
            video_packets = [
                packet for packet in packets if packet.stream.type == "video"
            ]
            if video_packets:
                # The mp4 muxer starts decode times at the first frame's PTS
                # (video_dts_shift) and shifts presentation times by that
                # frame's read-back PTS - DTS: undo both
                video_pts_shift = video_packets[0].pts - video_packets[0].dts  # type: ignore[operator]
                for packet in video_packets:
                    packet.pts -= video_pts_shift  # type: ignore[operator]
                    packet.dts -= segment.video_dts_shift  # type: ignore[operator]

            # Recalculate pts adjustments on first segment and on any discontinuity
            # We are assuming time base is the same across all discontinuities
            if segment.new_init and pts_adjuster["video"] is not None:
                # A new init within a stream keeps its timestamps
                last_stream_id = segment.stream_id
            if last_stream_id != segment.stream_id:
                last_stream_id = segment.stream_id
                # Move the earliest presentation time to the running duration,
                # in av.time_base units
                offset = running_duration - av.time_base * min(
                    (packet.pts * packet.time_base for packet in packets),  # type: ignore[operator]
                    default=0,
                )
                pts_adjuster["video"] = int(
                    offset / (av.time_base * source_v.time_base)
                )
                if source_a:
                    pts_adjuster["audio"] = int(
                        offset / (av.time_base * source_a.time_base)
                    )

            # Remux
            for packet in packets:
                packet.pts += pts_adjuster[packet.stream.type]  # type: ignore[operator]
                packet.dts += pts_adjuster[packet.stream.type]  # type: ignore[operator]
                # The mp4 muxer aborts the recording on non monotonic dts
                if (
                    prev_dts := last_dts.get(packet.stream.type)
                ) is not None and packet.dts <= prev_dts:
                    continue
                last_dts[packet.stream.type] = packet.dts
                # With B-frames the last frame in decode order does not end last
                running_duration = max(
                    running_duration,
                    math.ceil(
                        av.time_base
                        * (packet.pts + (packet.duration or 0))
                        * packet.time_base
                    ),
                )
                stream = output_v if packet.stream.type == "video" else output_a
                assert stream
                packet.stream = stream
                output.mux(packet)

            source.close()

        def write_transform_matrix_and_rename(video_path: str) -> None:
            """Update the transform matrix and write to the desired filename."""
            with (
                open(video_path + ".tmp", mode="rb") as in_file,
                open(video_path, mode="wb") as out_file,
            ):
                init = transform_init(
                    read_init(in_file), self.dynamic_stream_settings.orientation
                )
                out_file.write(init)
                in_file.seek(len(init))
                while chunk := in_file.read(DEFAULT_BUFFER_SIZE):
                    out_file.write(chunk)
            os.remove(video_path + ".tmp")

        def prepare_recording(segments: deque[Segment]) -> None:
            """Create the recording directory and write completed lookback segments."""
            os.makedirs(os.path.dirname(self.video_path), exist_ok=True)
            while len(segments) > 1:  # The last segment is in progress
                write_segment(segments.popleft())

        def finish_writing(segments: deque[Segment]) -> None:
            """Finish writing output."""
            # Should only have 0 or 1 segments, but loop through just in case
            while segments:
                write_segment(segments.popleft())
            if output is None:
                _LOGGER.error("Recording failed to capture anything")
                return
            output.close()
            try:
                write_transform_matrix_and_rename(self.video_path)
            except FileNotFoundError:
                _LOGGER.error(
                    (
                        "Error writing to '%s'. There are likely multiple recordings"
                        " writing to the same file"
                    ),
                    self.video_path,
                )

        await self._hass.async_add_executor_job(prepare_recording, self._segments)
        # Make sure the first segment has been added
        if not self._segments:
            await self.recv()
        # Write segments as soon as they are completed
        while not self.idle:
            await self.recv()
            await self._hass.async_add_executor_job(
                write_segment, self._segments.popleft()
            )
        # Write remaining segments and close output
        await self._hass.async_add_executor_job(finish_writing, self._segments)
