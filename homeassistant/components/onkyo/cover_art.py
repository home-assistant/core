"""Cover art of the NET/USB player."""

import asyncio

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

FETCH_TIMEOUT = 10


async def async_fetch_cover_art(
    hass: HomeAssistant, url: str
) -> tuple[bytes | None, str | None]:
    """Fetch the cover art from the receiver."""
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            response = await session.get(url)
            response.raise_for_status()
            body = await response.read()
    except aiohttp.ClientError, TimeoutError:
        return None, None
    return decode_cover_art(body, response.content_type)


def decode_cover_art(
    body: bytes, content_type: str | None
) -> tuple[bytes | None, str | None]:
    """Remove the header lines the receiver puts in front of the image.

    These receivers answer with a few header-like lines in front of the image
    ("Content-size: 129128", "Content-type: image/jpeg", empty line). An image
    shorter than the stated size is treated as a failed fetch.
    """
    if body[:13].lower() != b"content-size:":
        return body, content_type
    # Read the header lines up to the empty one, with LF or CRLF endings
    rest = body
    size: int | None = None
    while True:
        line, found, rest = rest.partition(b"\n")
        if not found:
            return None, None
        line = line.rstrip(b"\r")
        if not line:
            break
        name, _, value = line.partition(b":")
        name = name.strip().lower()
        value = value.strip()
        if name == b"content-size":
            if not value.isdigit():
                return None, None
            size = int(value)
        elif name == b"content-type":
            # Keep only the type, without parameters such as a charset
            mime_type = value.partition(b";")[0].strip()
            content_type = mime_type.decode("ascii", "replace")
    if size is None or len(rest) < size:
        return None, None
    return rest, content_type
