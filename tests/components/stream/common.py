"""Collection of test helpers."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from fractions import Fraction
import functools
from functools import partial
import io
import threading

import av
import numpy as np

from homeassistant.components.camera import DynamicStreamSettings
from homeassistant.components.stream import Stream
from homeassistant.components.stream.core import Orientation, Segment
from homeassistant.components.stream.fmp4utils import (
    TRANSFORM_MATRIX_TOP,
    XYW_ROW,
    find_box,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

FAKE_TIME = dt_util.utcnow()

# Segment with defaults filled in for use in tests
DefaultSegment = partial(
    Segment,
    init=None,
    stream_id=0,
    start_time=FAKE_TIME,
    _stream_outputs=[],
)

AUDIO_SAMPLE_RATE = 8000


@asynccontextmanager
async def worker_lifetime(
    hass: HomeAssistant, stream: Stream, *, request_quit: bool = False
) -> AsyncIterator[threading.Thread]:
    """Scope a started stream's worker thread; on exit it has finished.

    The thread is captured on entry, before anything yields, because
    worker_finished() clears stream._thread once the worker exits. With
    request_quit the worker is told to stop rather than run to completion.
    The body's exception propagates without joining, so a paused worker fails
    the test instead of hanging it.
    """
    worker = stream._thread
    control = stream._worker_control
    assert worker is not None, "start the stream before entering"
    assert control is not None, "start the stream before entering"
    yield worker
    if request_quit:
        control.interrupt.set()
    await hass.async_add_executor_job(worker.join)
    if stream._thread is worker:
        stream._thread = None
        stream._worker_control = None
    await hass.async_block_till_done()


def stream_teardown():
    """Perform test teardown."""
    frame_image_data.cache_clear()


def generate_audio_frame(pcm_mulaw=False):
    """Generate a blank audio frame."""
    if pcm_mulaw:
        audio_frame = av.AudioFrame(format="s16", layout="mono", samples=1)
        audio_bytes = b"\x00\x00"
    else:
        audio_frame = av.AudioFrame(format="dbl", layout="mono", samples=1024)
        audio_bytes = b"\x00\x00\x00\x00\x00\x00\x00\x00" * 1024
    audio_frame.planes[0].update(audio_bytes)
    audio_frame.sample_rate = AUDIO_SAMPLE_RATE
    audio_frame.time_base = Fraction(1, AUDIO_SAMPLE_RATE)
    return audio_frame


@functools.lru_cache(maxsize=1024)
def frame_image_data(frame_i, total_frames):
    """Generate image content for a frame of a video."""
    color = [
        np.round(
            255 * (0.5 + 0.5 * np.sin(2 * np.pi * (c / 3 + frame_i / total_frames)))
        )
        for c in range(3)
    ]
    return np.full((480, 320, 3), color, dtype=np.uint8)


def generate_video(encoder, container_format, duration, size=(480, 320), options=None):
    """Generate a test video.

    See: http://docs.mikeboers.com/pyav/develop/cookbook/numpy.html
    """

    fps = 24
    total_frames = duration * fps

    output = io.BytesIO()
    output.name = "test.mov" if container_format == "mov" else "test.mp4"
    container = av.open(output, mode="w", format=container_format)

    stream = container.add_stream(encoder, rate=fps)
    stream.width, stream.height = size
    stream.pix_fmt = "yuv420p"
    stream.options.update({"g": str(fps), "keyint_min": str(fps), **(options or {})})

    for frame_i in range(total_frames):
        img = frame_image_data(frame_i, total_frames)
        frame = av.VideoFrame.from_ndarray(img, format="rgb24")
        for packet in stream.encode(frame):
            container.mux(packet)

    # Flush stream
    for packet in stream.encode():
        container.mux(packet)

    # Close the file
    container.close()
    output.seek(0)

    return output


def generate_h264_video(container_format="mp4", duration=5):
    """Generate a test video with libx264."""
    return generate_video("libx264", container_format, duration)


def generate_h265_video(container_format="mp4", duration=5):
    """Generate a test video with libx265."""
    return generate_video("libx265", container_format, duration)


def split_hevc_nal_units(data, nal_types):
    """Split an Annex B access unit into the NAL units of the given types and the rest."""
    nal_units = data.split(b"\x00\x00\x01")
    selected = [
        nal_unit for nal_unit in nal_units[1:] if (nal_unit[0] >> 1) & 0x3F in nal_types
    ]
    rest = [nal_units[0]] + [
        nal_unit
        for nal_unit in nal_units[1:]
        if (nal_unit[0] >> 1) & 0x3F not in nal_types
    ]
    return b"".join(b"\x00\x00\x01" + nal_unit for nal_unit in selected), (
        b"\x00\x00\x01".join(rest)
    )


def _rbsp_bits(nal_unit):
    """Return the RBSP bits of a NAL unit without the stop bit and alignment."""
    rbsp = nal_unit[2:].replace(b"\x00\x00\x03", b"\x00\x00")
    return "".join(f"{byte:08b}" for byte in rbsp).rstrip("0")[:-1]


def _nal_unit_from_bits(header, bits):
    """Return a NAL unit from its header and RBSP bits, with emulation prevention."""
    bits += "1"
    bits += "0" * (-len(bits) % 8)
    nal_unit = bytearray(header)
    zeros = 0
    for byte in int(bits, 2).to_bytes(len(bits) // 8):
        if zeros >= 2 and byte <= 3:
            nal_unit.append(3)
            zeros = 0
        nal_unit.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(nal_unit)


def _exp_golomb(value):
    """Return the unsigned Exp-Golomb code of a value."""
    code = f"{value + 1:b}"
    return "0" * (len(code) - 1) + code


def _exp_golomb_end(bits, pos):
    """Return the position after the unsigned Exp-Golomb code at pos."""
    leading_zeros = bits.index("1", pos) - pos
    return pos + 2 * leading_zeros + 1


def hevc_pps_with_id(pps, pps_id, sps_id=0):
    """Return a copy of a PPS NAL unit with its ID and its SPS ID replaced."""
    bits = _rbsp_bits(pps)
    # pps_pic_parameter_set_id, pps_seq_parameter_set_id
    rest = _exp_golomb_end(bits, _exp_golomb_end(bits, 0))
    return _nal_unit_from_bits(
        pps[:2], _exp_golomb(pps_id) + _exp_golomb(sps_id) + bits[rest:]
    )


def hevc_sps_with_id(sps, sps_id):
    """Return a copy of an SPS NAL unit without sub-layers with its ID replaced."""
    bits = _rbsp_bits(sps)
    assert bits[4:7] == "000"  # sps_max_sub_layers_minus1
    # VPS ID, sub-layers and nesting flag (8 bits), profile_tier_level (96 bits)
    pos = 8 + 96
    return _nal_unit_from_bits(
        sps[:2],
        bits[:pos] + _exp_golomb(sps_id) + bits[_exp_golomb_end(bits, pos) :],
    )


def hevc_slice_with_pps_15(nal_unit):
    """Return a copy of a slice NAL unit that uses PPS 15 instead of PPS 0.

    The ID's code grows by 8 bits, so the slice data stays byte aligned.
    """
    rbsp = nal_unit[2:].replace(b"\x00\x00\x03", b"\x00\x00")
    bits = f"{int.from_bytes(rbsp):0{len(rbsp) * 8}b}"
    # first_slice_segment_in_pic_flag, no_output_of_prior_pics_flag (IRAP only)
    pos = 2 if 16 <= (nal_unit[0] >> 1) & 0x3F <= 23 else 1
    assert bits[pos] == "1"  # slice_pic_parameter_set_id 0
    bits = bits[:pos] + _exp_golomb(15) + bits[pos + 1 :]
    return _nal_unit_from_bits(nal_unit[:2], bits.rstrip("0")[:-1])


def hevc_with_vps_id_1(nal_unit):
    """Return a copy of a VPS or SPS NAL unit with its VPS ID replaced by 1."""
    # Both start with the ID, u(4)
    return _nal_unit_from_bits(nal_unit[:2], "0001" + _rbsp_bits(nal_unit)[4:])


def hevc_with_separate_ids(data):
    """Return an Annex B access unit that uses VPS 1, SPS 1 and PPS 15, not 0."""
    start, *nal_units = data.split(b"\x00\x00\x01")
    result = [start]
    for nal_unit in nal_units:
        nal_type = (nal_unit[0] >> 1) & 0x3F
        if nal_type == 32:
            nal_unit = hevc_with_vps_id_1(nal_unit.rstrip(b"\x00"))
        elif nal_type == 33:
            nal_unit = hevc_with_vps_id_1(hevc_sps_with_id(nal_unit.rstrip(b"\x00"), 1))
        elif nal_type == 34:
            nal_unit = hevc_pps_with_id(nal_unit.rstrip(b"\x00"), 15, 1)
        elif nal_type < 32:
            nal_unit = hevc_slice_with_pps_15(nal_unit)
        result.append(nal_unit)
    return b"\x00\x00\x01".join(result)


def generate_video_with_size_change(
    encoder,
    sizes,
    duration,
    keyframe_vps=True,
    first_size_keyframe_sets=True,
    extra_pps=False,
    change_at_dts_zero=False,
    stale_extradata=False,
    sps_id_switch=False,
    separate_ids=False,
    last_size_keyframe_sets=True,
    first_size_sar=None,
):
    """Generate an MPEG-TS video whose picture size changes at a keyframe.

    Each size is encoded separately for `duration` seconds and carries its own
    in-band parameter sets, repeated at every keyframe. With `keyframe_vps`
    False, only the first keyframe carries a VPS. With
    `first_size_keyframe_sets` False, the keyframes of the first size carry no
    parameter sets; they come once, ahead of the second packet (the stream's
    extradata), as with a source that sends them out of band. With
    `extra_pps`, the first keyframe (the stream's extradata) also carries a
    copy of its PPS with ID 1, which no later keyframe repeats. With
    `change_at_dts_zero`, timestamps start negative and the first keyframe of
    the second size has DTS 0. With `stale_extradata`, a non-key packet ahead
    of the first keyframe carries the parameter sets of the last size, which
    become the stream's extradata. With `sps_id_switch`, the sizes after the
    first use SPS ID 1. With `separate_ids`, every second size uses VPS ID
    1, SPS ID 1 and PPS ID 15. With `last_size_keyframe_sets` False, the
    keyframes of the last size carry no parameter sets. `first_size_sar` is the
    x265 `sar` of the first size.
    """
    options = {"x265-params": "repeat-headers=1"} if encoder == "libx265" else {}
    parts = [
        av.open(
            generate_video(
                encoder,
                "mpegts",
                duration,
                size,
                {"x265-params": f"repeat-headers=1:sar={first_size_sar}"}
                if first_size_sar and not index
                else options,
            )
        )
        for index, size in enumerate(sizes)
    ]
    part_packets = [
        [packet for packet in part.demux(video=0) if packet.dts is not None]
        for part in parts
    ]
    lengths = [
        packets[-1].dts + packets[-1].duration - packets[0].dts
        for packets in part_packets
    ]
    output = io.BytesIO()
    container = av.open(
        output, mode="w", format="mpegts", options={"avoid_negative_ts": "disabled"}
    )
    stream = container.add_stream_from_template(parts[0].streams.video[0])
    offset = -lengths[0] if change_at_dts_zero else 0
    if stale_extradata:
        parameter_sets, _ = split_hevc_nal_units(
            bytes(part_packets[-1][0]), {32, 33, 34}
        )
        # A non-key access unit, so the stream starts at the next keyframe
        stale = av.Packet(parameter_sets + bytes(part_packets[-1][1]))
        stale.pts = stale.dts = offset - 1
        stale.time_base = part_packets[0][0].time_base
        stale.stream = stream
        container.mux(stale)
    for part_index, (packets, length) in enumerate(
        zip(part_packets, lengths, strict=True)
    ):
        shift = offset - packets[0].dts
        out_of_band = b""
        for packet_index, packet in enumerate(packets):
            first = not part_index and not packet_index
            nal_types = set()
            if not keyframe_vps and not first:
                nal_types.add(32)
            if not first_size_keyframe_sets and not part_index:
                nal_types.update((32, 33, 34))
            if not last_size_keyframe_sets and part_index == len(sizes) - 1:
                nal_types.update((32, 33, 34))
            data = bytes(packet)
            if nal_types:
                removed, data = split_hevc_nal_units(data, nal_types)
                if first:
                    out_of_band = removed
                elif packet_index == 1:
                    data = out_of_band + data
            if sps_id_switch and part_index and packet.is_keyframe:
                sps, _ = split_hevc_nal_units(data, {33})
                pps, _ = split_hevc_nal_units(data, {34})
                sps, pps = sps[3:].rstrip(b"\x00"), pps[3:].rstrip(b"\x00")
                data = data.replace(sps, hevc_sps_with_id(sps, 1), 1).replace(
                    pps, hevc_pps_with_id(pps, 0, 1), 1
                )
            if separate_ids and part_index % 2:
                data = hevc_with_separate_ids(data)
            if extra_pps and first:
                pps, _ = split_hevc_nal_units(data, {34})
                data = data.replace(
                    pps,
                    pps
                    + b"\x00\x00\x01"
                    + hevc_pps_with_id(pps[3:].rstrip(b"\x00"), 1),
                    1,
                )
            if data != bytes(packet):
                stripped = av.Packet(data)
                stripped.pts, stripped.dts = packet.pts, packet.dts
                stripped.time_base = packet.time_base
                stripped.is_keyframe = packet.is_keyframe
                packet = stripped
            packet.pts += shift
            packet.dts += shift
            packet.stream = stream
            container.mux(packet)
        offset += length
    for part in parts:
        part.close()
    container.close()
    output.seek(0)
    return output


def remux_with_audio(source, container_format, audio_codec):
    """Remux an existing source with new audio."""
    av_source = av.open(source, mode="r")
    output = io.BytesIO()
    output.name = "test.mov" if container_format == "mov" else "test.mp4"
    container = av.open(output, mode="w", format=container_format)
    container.add_stream_from_template(av_source.streams.video[0])

    a_packet = None
    last_a_dts = -1
    if audio_codec is not None:
        if audio_codec == "empty":  # empty we add a stream but don't mux any audio
            astream = container.add_stream("aac", AUDIO_SAMPLE_RATE)
        else:
            astream = container.add_stream(audio_codec, AUDIO_SAMPLE_RATE)
            # Need to do it multiple times for some reason
            while not a_packet:
                a_packets = astream.encode(
                    generate_audio_frame(pcm_mulaw=audio_codec == "pcm_mulaw")
                )
                if a_packets:
                    a_packet = a_packets[0]

    # open original source and iterate through video packets
    for packet in av_source.demux(video=0):
        if not packet.dts:
            continue
        container.mux(packet)
        if a_packet is not None:
            a_packet.pts = int(packet.dts * packet.time_base / a_packet.time_base)
            while (
                a_packet.pts * a_packet.time_base
                < (packet.dts + packet.duration) * packet.time_base
            ):
                a_packet.dts = a_packet.pts
                if (
                    a_packet.dts > last_a_dts
                ):  # avoid writing same dts twice in case of rounding
                    container.mux(a_packet)
                    last_a_dts = a_packet.dts
                a_packet.pts += a_packet.duration

    # Close the file
    container.close()
    output.seek(0)

    return output


def assert_mp4_has_transform_matrix(mp4: bytes, orientation: Orientation):
    """Assert that the mp4 (or init) has the proper transformation matrix."""
    # Find moov
    moov_location = next(find_box(mp4, b"moov"))
    mvhd_location = next(find_box(mp4, b"trak", moov_location))
    tkhd_location = next(find_box(mp4, b"tkhd", mvhd_location))
    tkhd_length = int.from_bytes(
        mp4[tkhd_location : tkhd_location + 4], byteorder="big"
    )
    assert (
        mp4[tkhd_location + tkhd_length - 44 : tkhd_location + tkhd_length - 8]
        == TRANSFORM_MATRIX_TOP[orientation] + XYW_ROW
    )


def dynamic_stream_settings():
    """Create new dynamic stream settings."""
    return DynamicStreamSettings()
