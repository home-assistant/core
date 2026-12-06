"""Tests for UniFi Protect go2rtc platform."""

from unittest.mock import Mock

import pytest

from homeassistant.components.unifiprotect.go2rtc import async_modify_stream_source
from homeassistant.core import HomeAssistant


@pytest.mark.parametrize(
    ("source_url", "expected_source"),
    [
        (
            "rtsps://192.168.0.1:7441/token",
            "rtsps://192.168.0.1:7441/token#keyframe=resetup",
        ),
        (
            "rtsp://192.168.0.1:7447/token",
            "rtsp://192.168.0.1:7447/token#keyframe=resetup",
        ),
        (
            "rtsps://192.168.0.1:7441/token#keyframe=replay",
            "rtsps://192.168.0.1:7441/token#keyframe=replay",
        ),
        (
            "ffmpeg:rtsps://192.168.0.1:7441/token#video=h264#audio=copy#rotate=90",
            "ffmpeg:rtsps://192.168.0.1:7441/token#video=h264#audio=copy#rotate=90",
        ),
        (
            "https://192.168.0.1/stream.m3u8",
            "https://192.168.0.1/stream.m3u8",
        ),
    ],
)
def test_async_modify_stream_source(
    hass: HomeAssistant,
    source_url: str,
    expected_source: str,
) -> None:
    """Test UniFi Protect go2rtc stream source modification."""
    camera = Mock()
    assert async_modify_stream_source(hass, camera, source_url) == expected_source
