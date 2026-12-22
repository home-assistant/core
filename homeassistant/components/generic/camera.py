"""Support for IP Cameras."""

import asyncio
from collections.abc import Mapping
from contextvars import ContextVar
import logging
import time
from typing import Any, override

from aiohttp import web
import httpx2
import probatio
import yarl

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import (
    CONF_RTSP_TRANSPORT,
    CONF_USE_WALLCLOCK_AS_TIMESTAMPS,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_AUTHENTICATION,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    CONTENT_TYPE_MULTIPART,
    HTTP_DIGEST_AUTHENTICATION,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.template import Template

from . import DOMAIN
from .const import (
    CONF_CONTENT_TYPE,
    CONF_FRAMERATE,
    CONF_LIMIT_REFETCH_TO_URL_CHANGE,
    CONF_STILL_IMAGE_URL,
    CONF_STREAM_SOURCE,
    GET_IMAGE_TIMEOUT,
    SECTION_ADVANCED,
)

_LOGGER = logging.getLogger(__name__)

_last_fetch_failed: ContextVar[bool] = ContextVar("last_fetch_failed", default=False)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a generic IP Camera."""

    async_add_entities(
        [GenericCamera(hass, entry.options, entry.entry_id, entry.title)]
    )


def generate_auth(device_info: Mapping[str, Any]) -> httpx2.Auth | None:
    """Generate httpx2.Auth object from credentials."""
    username: str | None = device_info.get(CONF_USERNAME)
    password: str | None = device_info.get(CONF_PASSWORD)
    if username and password:
        if (
            device_info[SECTION_ADVANCED].get(CONF_AUTHENTICATION)
            == HTTP_DIGEST_AUTHENTICATION
        ):
            return httpx2.DigestAuth(username=username, password=password)
        return httpx2.BasicAuth(username=username, password=password)
    return None


class GenericCamera(Camera):
    """A generic implementation of an IP camera."""

    _last_image: bytes | None
    _last_update: float
    _update_lock: asyncio.Lock

    def __init__(
        self,
        hass: HomeAssistant,
        device_info: Mapping[str, Any],
        identifier: str,
        title: str,
    ) -> None:
        """Initialize a generic camera."""
        super().__init__()
        self.hass = hass
        self._attr_unique_id = identifier
        self._authentication = device_info.get(CONF_AUTHENTICATION)
        self._username = device_info.get(CONF_USERNAME)
        self._password = device_info.get(CONF_PASSWORD)
        self._name = device_info.get(CONF_NAME, title)
        self._still_image_url = device_info.get(CONF_STILL_IMAGE_URL)
        if self._still_image_url:
            self._still_image_url = Template(self._still_image_url, hass)
        self._stream_source = device_info.get(CONF_STREAM_SOURCE)
        if self._stream_source:
            self._stream_source = Template(self._stream_source, hass)
            self._attr_supported_features = CameraEntityFeature.STREAM
        self._limit_refetch = device_info[SECTION_ADVANCED].get(
            CONF_LIMIT_REFETCH_TO_URL_CHANGE, False
        )
        self._attr_frame_interval = 1 / device_info[SECTION_ADVANCED][CONF_FRAMERATE]
        self.content_type = device_info[CONF_CONTENT_TYPE]
        self.verify_ssl = device_info[SECTION_ADVANCED][CONF_VERIFY_SSL]
        if rtsp_transport := device_info[SECTION_ADVANCED].get(CONF_RTSP_TRANSPORT):
            self.stream_options[CONF_RTSP_TRANSPORT] = rtsp_transport
        self._auth = generate_auth(device_info)
        if device_info[SECTION_ADVANCED].get(CONF_USE_WALLCLOCK_AS_TIMESTAMPS):
            self.stream_options[CONF_USE_WALLCLOCK_AS_TIMESTAMPS] = True

        self._last_url = None
        self._last_image = None
        self._last_update = 0.0
        self._update_lock = asyncio.Lock()

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            manufacturer="Generic",
        )

    @property
    @override
    def use_stream_for_stills(self) -> bool:
        """Whether or not to use stream to generate stills."""
        return not self._still_image_url

    @override
    async def handle_async_still_stream(
        self, request: web.Request, interval: float
    ) -> web.StreamResponse:
        """Generate an MJPEG stream, resending cached images after failed fetches."""
        response = web.StreamResponse()
        response.content_type = CONTENT_TYPE_MULTIPART.format("--frameboundary")
        await response.prepare(request)

        async def write_to_mjpeg_stream(img_bytes: bytes) -> None:
            """Write image to stream."""
            await response.write(
                bytes(
                    "--frameboundary\r\n"
                    f"Content-Type: {self.content_type}\r\n"
                    f"Content-Length: {len(img_bytes)}\r\n\r\n",
                    "utf-8",
                )
                + img_bytes
                + b"\r\n"
            )

        last_image: bytes | None = None
        recovering = False
        last_poll_failed = False

        while True:
            last_fetch = time.monotonic()
            img_bytes = await self.async_camera_image()
            if not img_bytes:
                break

            failed = _last_fetch_failed.get()
            unchanged = img_bytes == last_image

            if failed:
                # A failed fetch returns the cached image. Resend it so
                # Chromium paints it, including a newer image from another
                # request. A non-failed poll ends the current outage.
                if not last_poll_failed or not unchanged:
                    await write_to_mjpeg_stream(img_bytes)
                    if not unchanged:
                        await write_to_mjpeg_stream(img_bytes)
                    last_image = img_bytes
                recovering = True
            elif not unchanged:
                await write_to_mjpeg_stream(img_bytes)
                # Chromium paints the n-1 part. Duplicate the first frame and
                # the first frame after failed fetches so they show.
                # https://issues.chromium.org/issues/41199053
                # https://issues.chromium.org/issues/40791855
                if last_image is None or recovering:
                    await write_to_mjpeg_stream(img_bytes)
                last_image = img_bytes
                recovering = False

            last_poll_failed = failed

            next_fetch = last_fetch + interval
            now = time.monotonic()
            if next_fetch > now:
                await asyncio.sleep(next_fetch - now)

        return response

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        _last_fetch_failed.set(False)
        if not self._still_image_url:
            return None
        try:
            url = self._still_image_url.async_render(parse_result=False)
        # pylint: disable-next=home-assistant-action-swallowed-exception
        except TemplateError as err:
            _last_fetch_failed.set(True)
            _LOGGER.error("Error parsing template %s: %s", self._still_image_url, err)
            return self._last_image

        try:
            probatio.Schema(probatio.Url())(url)
        except probatio.Invalid as err:
            _last_fetch_failed.set(True)
            _LOGGER.warning("Invalid URL '%s': %s, returning last image", url, err)
            return self._last_image

        if url == self._last_url and self._limit_refetch:
            return self._last_image

        async with self._update_lock:
            if (
                self._last_image is not None
                and url == self._last_url
                and self._last_update + self._attr_frame_interval > time.time()
            ):
                return self._last_image

            try:
                update_time = time.time()
                async_client = get_async_client(self.hass, verify_ssl=self.verify_ssl)
                response = await async_client.get(
                    url,
                    auth=self._auth,
                    follow_redirects=True,
                    timeout=GET_IMAGE_TIMEOUT,
                )
                response.raise_for_status()
                self._last_image = response.content
                self._last_update = update_time

            except httpx2.TimeoutException:
                _last_fetch_failed.set(True)
                _LOGGER.error("Timeout getting camera image from %s", self._name)
                return self._last_image
            except (httpx2.RequestError, httpx2.HTTPStatusError) as err:
                _last_fetch_failed.set(True)
                _LOGGER.error(
                    "Error getting new camera image from %s: %s", self._name, err
                )
                return self._last_image

            self._last_url = url
            return self._last_image

    @property
    @override
    def name(self) -> str:
        """Return the name of this device."""
        return self._name

    @override
    async def stream_source(self) -> str | None:
        """Return the source of the stream."""
        if self._stream_source is None:
            return None

        try:
            stream_url = self._stream_source.async_render(parse_result=False)
            url = yarl.URL(stream_url)
            if (
                not url.user
                and not url.password
                and self._username
                and self._password
                and url.is_absolute()
            ):
                url = url.with_user(self._username).with_password(self._password)
            return str(url)
        except TemplateError as err:
            _LOGGER.error("Error parsing template %s: %s", self._stream_source, err)
            return None
