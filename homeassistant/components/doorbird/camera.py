"""Support for viewing the camera feed from a DoorBird video doorbell."""

import asyncio
import datetime as dt
import logging
from typing import override

import aiohttp

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .deprecation import async_should_create_deprecated_entity
from .entity import DoorBirdEntity
from .models import DoorBirdConfigEntry, DoorBirdData
from .util import get_mac_address_from_door_station_info

_LAST_VISITOR_INTERVAL = dt.timedelta(minutes=2)
_LAST_MOTION_INTERVAL = dt.timedelta(seconds=30)
_LIVE_INTERVAL = dt.timedelta(seconds=45)
_LOGGER = logging.getLogger(__name__)
_TIMEOUT = 15  # seconds
_NEVER = dt.datetime.min.replace(tzinfo=dt.UTC)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DoorBirdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DoorBird camera platform."""
    door_bird_data = config_entry.runtime_data
    door_station = door_bird_data.door_station
    device = door_station.device
    mac_addr = get_mac_address_from_door_station_info(door_bird_data.door_station_info)
    entity_registry = er.async_get(hass)
    live_refresh_event_names = [
        *door_station.event_names_of_type("doorbell"),
        *door_station.event_names_of_type("motion"),
    ]

    entities = [
        DoorBirdCamera(
            door_bird_data,
            device.live_image_url,
            "live",
            _LIVE_INTERVAL,
            device.rtsp_live_video_url,
            refresh_event_names=live_refresh_event_names,
        ),
        # Not every model serves the 1080p stream
        DoorBirdCamera(
            door_bird_data,
            device.live_image_url,
            "live_1080p",
            _LIVE_INTERVAL,
            device.rtsp_live_video_1080p_url,
            refresh_event_names=live_refresh_event_names,
            enabled_default=False,
        ),
    ]

    for camera_id, history_type, interval in (
        ("last_ring", "doorbell", _LAST_VISITOR_INTERVAL),
        ("last_motion", "motionsensor", _LAST_MOTION_INTERVAL),
    ):
        if async_should_create_deprecated_entity(
            hass,
            entity_registry,
            config_entry_id=config_entry.entry_id,
            platform_domain=Platform.CAMERA,
            entity_unique_id=f"{mac_addr}_{camera_id}",
            issue_id=f"deprecated_camera_{mac_addr}_{camera_id}",
            translation_key=f"deprecated_camera_{camera_id}",
        ):
            entities.append(
                DoorBirdCamera(
                    door_bird_data,
                    device.history_image_url(1, history_type),
                    camera_id,
                    interval,
                )
            )

    async_add_entities(entities)


class DoorBirdCamera(DoorBirdEntity, Camera):
    """The camera on a DoorBird device."""

    def __init__(
        self,
        door_bird_data: DoorBirdData,
        url: str,
        camera_id: str,
        interval: dt.timedelta,
        stream_url: str | None = None,
        *,
        refresh_event_names: list[str] | None = None,
        enabled_default: bool = True,
    ) -> None:
        """Initialize the camera on a DoorBird device."""
        super().__init__(door_bird_data)
        self._attr_entity_registry_enabled_default = enabled_default
        self._url = url
        self._stream_url = stream_url
        self._attr_translation_key = camera_id
        self._last_image: bytes | None = None
        if self._stream_url:
            self._attr_supported_features = CameraEntityFeature.STREAM
        self._interval = interval
        self._last_update = _NEVER
        self._attr_unique_id = f"{self._mac_addr}_{camera_id}"
        self._refresh_event_names = refresh_event_names or []
        self._event_generation = 0
        self._fetch_lock = asyncio.Lock()

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the events that make the cached image stale."""
        await super().async_added_to_hass()
        for event_name in self._refresh_event_names:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, f"{DOMAIN}_{event_name}", self._async_handle_event
                )
            )

    @callback
    def _async_handle_event(self) -> None:
        """Fetch a fresh image on the next request."""
        self._event_generation += 1
        self._last_update = _NEVER

    @override
    async def stream_source(self) -> str | None:
        """Return the stream source."""
        return self._stream_url

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Pull a still image from the camera."""
        # One fetch at a time, so a slower, older fetch can't overwrite a newer image
        async with self._fetch_lock:
            now = dt_util.utcnow()

            if self._last_image and now - self._last_update < self._interval:
                return self._last_image

            generation = self._event_generation
            try:
                self._last_image = await self._door_station.device.get_image(
                    self._url, timeout=_TIMEOUT
                )
            # pylint: disable-next=home-assistant-action-swallowed-exception
            except TimeoutError:
                _LOGGER.error("DoorBird %s: Camera image timed out", self.name)
                return self._last_image
            except aiohttp.ClientError as error:
                _LOGGER.error(
                    "DoorBird %s: Error getting camera image: %s", self.name, error
                )
                return self._last_image

            # An event during the fetch means this image predates it
            if generation == self._event_generation:
                self._last_update = now
            return self._last_image
