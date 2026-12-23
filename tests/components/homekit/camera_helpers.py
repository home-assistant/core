"""Shared HomeKit camera test helpers."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.homekit.type_cameras import Camera
from homeassistant.core import HomeAssistant

MOCK_AUDIO_PROXY_PORT = 23456
MOCK_START_STREAM_TLV = (
    "ARUCAQEBEDMD1QMXzEaatnKSQ2pxovYCNAEBAAIJAQECAgECAwEAAwsBAg"
    "AFAgLQAgMBHgQXAQFjAgQ768/RAwIrAQQEAAAAPwUCYgUDLAEBAwIMAQEBAg"
    "EAAwECBAEUAxYBAW4CBCzq28sDAhgABAQAAKBABgENBAEA"
)
MOCK_END_POINTS_TLV = (
    "ARAzA9UDF8xGmrZykkNqcaL2AgEAAxoBAQACDTE5Mi4xNjguMjA4LjUDAi7"
    "IBAKkxwQlAQEAAhDN0+Y0tZ4jzoO0ske9UsjpAw6D76oVXnoi7DbawIG4Cw"
    "UlAQEAAhCyGcROB8P7vFRDzNF2xrK1Aw6NdcLugju9yCfkWVSaVAYEDoAsA"
    "AcEpxV8AA=="
)


async def async_start_streaming(
    hass: HomeAssistant, acc: Camera, stream_tlv: str = MOCK_START_STREAM_TLV
) -> None:
    """Start streaming a camera."""
    acc.set_selected_stream_configuration(stream_tlv)
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()


async def async_setup_endpoints(hass: HomeAssistant, acc: Camera) -> None:
    """Set camera endpoints."""
    acc.set_endpoints(MOCK_END_POINTS_TLV)
    acc.run()
    await hass.async_block_till_done()


def mock_reader() -> Callable[..., Awaitable[AsyncMock]]:
    """Mock ffmpeg reader."""

    async def _readline(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0.1)

    async def _get_reader(*args: Any, **kwargs: Any) -> AsyncMock:
        return AsyncMock(readline=_readline)

    return _get_reader


def get_working_mock_ffmpeg() -> MagicMock:
    """Return a working ffmpeg."""
    ffmpeg = MagicMock()
    ffmpeg.open = AsyncMock(return_value=True)
    ffmpeg.close = AsyncMock(return_value=True)
    ffmpeg.kill = AsyncMock(return_value=True)
    ffmpeg.get_reader = mock_reader()
    return ffmpeg
