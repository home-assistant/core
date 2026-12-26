"""Support for Blink system camera."""

import asyncio
from collections.abc import Mapping
import logging
import threading
from typing import Any, override

from blinkpy.auth import UnauthorizedError
from blinkpy.camera import BlinkCamera as BlinkCameraAPI
from requests.exceptions import ChunkedEncodingError

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.os_error import os_write_error
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_BRAND, DOMAIN
from .coordinator import BlinkConfigEntry, BlinkUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Blink Camera."""

    coordinator = config_entry.runtime_data
    entities = [
        BlinkCamera(coordinator, name, camera)
        for name, camera in coordinator.api.cameras.items()
    ]

    async_add_entities(entities)


class BlinkCamera(CoordinatorEntity[BlinkUpdateCoordinator], Camera):
    """An implementation of a Blink Camera."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self, coordinator: BlinkUpdateCoordinator, name, camera: BlinkCameraAPI
    ) -> None:
        """Initialize a camera."""
        super().__init__(coordinator)
        Camera.__init__(self)
        self._camera = camera
        self._livestream = None
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        self._attr_unique_id = f"{camera.serial}-camera"  # pylint: disable=home-assistant-entity-unique-id-redundant-platform
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, camera.serial)},
            serial_number=camera.serial,
            sw_version=camera.version,
            name=name,
            manufacturer=DEFAULT_BRAND,
            model=camera.camera_type,
        )
        _LOGGER.debug("Initialized blink camera %s", self._camera.name)

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the camera attributes."""
        return self._camera.attributes

    @override
    async def async_enable_motion_detection(self) -> None:
        """Enable motion detection for the camera."""
        try:
            await self._camera.async_arm(True)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_arm",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self._camera.motion_enabled = True
        await self.coordinator.async_refresh()

    @override
    async def async_disable_motion_detection(self) -> None:
        """Disable motion detection for the camera."""
        try:
            await self._camera.async_arm(False)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_disarm",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self._camera.motion_enabled = False
        await self.coordinator.async_refresh()

    @property
    @override
    def motion_detection_enabled(self) -> bool:
        """Return the state of the camera."""
        return self._camera.arm or False

    @property
    @override
    def brand(self) -> str | None:
        """Return the camera brand."""
        return DEFAULT_BRAND

    async def record(self) -> None:
        """Trigger camera to record a clip."""
        try:
            await self._camera.record()
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_clip",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self.async_write_ha_state()

    async def trigger_camera(self) -> None:
        """Trigger camera to take a snapshot."""
        try:
            await self._camera.snap_picture()
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_snap",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self.async_write_ha_state()

    @override
    def camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        try:
            return self._camera.image_from_cache
        except ChunkedEncodingError:
            _LOGGER.debug("Could not retrieve image for %s", self._camera.name)
            return None
        except TypeError:
            _LOGGER.debug("No cached image for %s", self._camera.name)
            return None

    async def save_recent_clips(self, file_path) -> None:
        """Save multiple recent clips to output directory."""
        if not await self.hass.async_add_executor_job(
            self.hass.config.is_allowed_path, file_path
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_path",
                translation_placeholders={"target": file_path},
            )

        try:
            await self._camera.save_recent_clips(output_dir=file_path)
        except OSError as err:
            raise os_write_error(err, file_path) from err
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

    async def save_video(self, filename) -> None:
        """Handle save video service calls."""
        if not await self.hass.async_add_executor_job(
            self.hass.config.is_allowed_path, filename
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_path",
                translation_placeholders={"target": filename},
            )

        try:
            await self._camera.video_to_file(filename)
        except OSError as err:
            raise os_write_error(err, filename) from err
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

    _attr_supported_features = CameraEntityFeature.STREAM

    @override
    async def async_create_stream(self) -> Stream | None:
        """Create a stream with custom ffmpeg options."""
        stream = await super().async_create_stream()
        if stream is None:
            _LOGGER.error("Unable to create stream for %s", self._camera.name)
            return None

        stream.pyav_options["f"] = "mpegts"
        stream.pyav_options["err_detect"] = "ignore_err"
        return stream

    @override
    async def stream_source(self) -> str | None:
        """Return the source of the stream."""
        if not self.is_streaming:
            livestream = await self._camera.init_livestream()
            if await livestream.start():
                _LOGGER.debug("%s started serving", self._camera.name)
                self._livestream = livestream
            else:
                _LOGGER.error("Unable to start stream for %s", self._camera.name)
                return None

            def executor_job(livestream, ready):
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(livestream.auth())
                ready.set()
                loop.run_until_complete(
                    asyncio.gather(livestream.recv(), livestream.send())
                )

            ready = threading.Event()

            task = self.hass.async_add_executor_job(executor_job, livestream, ready)
            if task:
                task.add_done_callback(self.async_stream_done_callback)

            await self.hass.async_add_executor_job(ready.wait, 10)

            name = f"livestream-{self._camera.serial}"
            task = self.hass.async_create_background_task(
                target=livestream.poll(), name=name, eager_start=False
            )
            if task:
                _LOGGER.debug("%s started streaming", self._camera.name)
                task.add_done_callback(self.async_stream_done_callback)
            else:
                _LOGGER.error("Unable to create stream task for %s", self._camera.name)
                return None

        if not self._livestream:
            _LOGGER.error("No livestream available for %s", self._camera.name)
            return None

        _LOGGER.debug("Stream URL for %s: %s", self._camera.name, self._livestream.url)
        return self._livestream.url

    @callback
    def async_stream_done_callback(self, task: Any) -> None:
        """Handle the completion of the stream task."""
        self.stream = None

        if self._livestream:
            self._livestream.stop()
            self._livestream = None
            self.async_write_ha_state()
            _LOGGER.debug("%s finished streaming", self._camera.name)
        else:
            _LOGGER.debug(
                "%s finished streaming, but no stream was active", self._camera.name
            )

    @property
    @override
    def is_streaming(self) -> bool:
        """Return True if the camera is streaming."""
        if self._livestream and self._livestream.is_serving:
            _LOGGER.debug("%s is streaming", self._camera.name)
            return True

        _LOGGER.debug("%s is NOT streaming", self._camera.name)
        return False
