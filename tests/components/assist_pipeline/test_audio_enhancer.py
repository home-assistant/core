"""Tests for Assist pipeline audio enhancement."""

from homeassistant.components.assist_pipeline.audio_enhancer import (
    MicroVadSpeexEnhancer,
)
from homeassistant.components.assist_pipeline.const import BYTES_PER_CHUNK


def test_micro_vad_speex_enhancer_vad_and_speex() -> None:
    """Test MicroVadSpeexEnhancer runs microVAD and speex audio enhancement."""
    enhancer = MicroVadSpeexEnhancer(
        auto_gain=15,
        noise_suppression=2,
        is_vad_enabled=True,
    )
    chunk = bytes(BYTES_PER_CHUNK)

    result = enhancer.enhance_chunk(chunk, timestamp_ms=10)
    assert isinstance(result.audio, bytes)
    assert len(result.audio) == BYTES_PER_CHUNK
    assert result.timestamp_ms == 10
    assert isinstance(result.speech_probability, float)

    enhancer.stop_vad()
    result_after_stop = enhancer.enhance_chunk(chunk, timestamp_ms=20)
    assert isinstance(result_after_stop.audio, bytes)
    assert len(result_after_stop.audio) == BYTES_PER_CHUNK
    assert result_after_stop.timestamp_ms == 20
    assert result_after_stop.speech_probability is None


def test_micro_vad_speex_enhancer_passthrough() -> None:
    """Test MicroVadSpeexEnhancer passes audio through when features are disabled."""
    enhancer = MicroVadSpeexEnhancer(
        auto_gain=0,
        noise_suppression=0,
        is_vad_enabled=False,
    )
    chunk = bytes(range(256)) + bytes(BYTES_PER_CHUNK - 256)

    result = enhancer.enhance_chunk(chunk, timestamp_ms=0)
    assert result.audio == chunk
    assert result.timestamp_ms == 0
    assert result.speech_probability is None
