"""Camera platform for the Bosch Smart Camera integration."""

import asyncio
from dataclasses import replace
from functools import partial
import logging
from typing import override

from bosch_shc_camera_client.cameras import (
    BoschCameraAuthError,
    BoschCameraConnectionError,
    BoschCameraInvalidResponseError,
)

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    get_dynamic_camera_stream_settings,
)
from homeassistant.components.stream import CONF_RTSP_TRANSPORT, Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import BoschCameraConfigEntry, BoschCameraCoordinator
from .entity import BoschCameraEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# Wait between attempts to give a preloaded stream a new session.
REOPEN_INTERVAL = 30


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BoschCameraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the cameras of the account."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _add_new_cameras() -> None:
        # Forget removed cameras so one that comes back gets a new entity.
        known.intersection_update(coordinator.data)
        new = set(coordinator.data) - known
        known.update(new)
        async_add_entities(BoschCamera(coordinator, camera_id) for camera_id in new)

    entry.async_on_unload(coordinator.async_add_listener(_add_new_cameras))
    _add_new_cameras()


class BoschCamera(BoschCameraEntity, Camera):
    """A camera of the account, showing the image of its latest event."""

    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: BoschCameraCoordinator, camera_id: str) -> None:
        """Initialize the camera."""
        super().__init__(coordinator, camera_id)
        Camera.__init__(self)
        self._reopen_task: asyncio.Task[None] | None = None
        self._removing = False
        # The TLS proxy only speaks TCP.
        self.stream_options[CONF_RTSP_TRANSPORT] = "tcp"
        self._attr_unique_id = camera_id

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the live session of the camera."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_stream_listener(
                self._camera_id, self._session_changed, self._async_stop_stream
            )
        )

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the image of the latest event."""
        return await self.coordinator.async_get_snapshot(self._camera_id)

    @override
    async def stream_source(self) -> str | None:
        """Return the address of the live stream."""
        if self._is_gone():
            # A queued stream request must not open a session after removal began.
            return None
        try:
            url = await self.coordinator.live_sessions.async_get_url(
                self._camera_id,
                self._is_streaming,
                partial(self.coordinator.async_session_changed, self._camera_id),
            )
        except BoschCameraAuthError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except (BoschCameraConnectionError, BoschCameraInvalidResponseError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="stream_failed"
            ) from err
        # Removal may have begun while the session opened.
        return None if self._is_gone() else url

    def _is_gone(self) -> bool:
        """Return whether the camera is being removed or left the camera list."""
        return self._removing or self._camera_id in self.coordinator.delisted_ids

    @override
    async def async_create_stream(self) -> Stream | None:
        """Create the stream, sparing the startup preload of other cameras a failure."""
        try:
            return await super().async_create_stream()
        except HomeAssistantError, TimeoutError:
            # The preload loop of the camera component stops at the first error.
            settings = await get_dynamic_camera_stream_settings(
                self.hass, self.entity_id
            )
            if not settings.preload_stream:
                raise
            _LOGGER.warning("Could not preload the live stream of a camera")
            return None

    @override
    async def async_refresh_providers(self, *, write_state: bool = True) -> None:
        """Skip provider discovery, it would open a live session for every camera."""

    def _is_streaming(self) -> bool:
        """Return whether a viewer is using the stream."""
        stream = self.stream
        return stream is not None and (
            any(not output.idle for output in stream.outputs().values())
            or stream.dynamic_stream_settings.preload_stream
        )

    @callback
    def _session_changed(self, url: str | None) -> None:
        """Follow a renewed session, or release the stream of an ended one."""
        if (stream := self.stream) is None:
            return
        if url:
            stream.update_source(url)
        elif stream.dynamic_stream_settings.preload_stream:
            # A preloaded worker keeps running after stop(), so it moves on.
            if self._reopen_task is None or self._reopen_task.done():
                self._reopen_task = (
                    self.coordinator.config_entry.async_create_background_task(
                        self.hass, self._async_reopen(stream), f"{DOMAIN} reopen"
                    )
                )
        else:
            self.stream = None
            self.coordinator.config_entry.async_create_task(self.hass, stream.stop())

    async def _async_reopen(self, stream: Stream) -> None:
        """Point a preloaded stream at a new session, retrying until it opens."""
        while self.stream is stream and self._is_streaming():
            try:
                source = await self.stream_source()
            except HomeAssistantError, TimeoutError:
                await asyncio.sleep(REOPEN_INTERVAL)
                continue
            if not self._is_streaming():
                # Nobody needs the stream anymore after the session opened.
                break
            stream.update_source(str(source))
            return
        if self.stream is stream:
            self.stream = None
            await stream.stop()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop the stream, its worker keeps retrying a closed proxy otherwise."""
        self._removing = True
        await self._async_stop_stream()
        # Closed last: a running worker would reopen the session otherwise.
        await self.coordinator.live_sessions.async_close(self._camera_id)

    async def _async_stop_stream(self) -> None:
        """Stop the stream and any pending reopen of it."""
        if self._reopen_task:
            self._reopen_task.cancel()
            await asyncio.wait([self._reopen_task])
        if (stream := self.stream) is not None:
            # The settings object is cached per entity, so only the stream's copy changes.
            stream.dynamic_stream_settings = replace(
                stream.dynamic_stream_settings, preload_stream=False
            )
            self.stream = None
            await stream.stop()

    @property
    @override
    def available(self) -> bool:
        """Return whether the camera is part of the latest camera list."""
        return super().available and self._camera_id in self.coordinator.data
