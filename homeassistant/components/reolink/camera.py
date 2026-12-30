"""Component providing support for Reolink IP cameras."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import override

from reolink_aio.api import Host

from homeassistant.components.camera import (
    Camera,
    CameraEntityCapabilities,
    CameraEntityDescription,
    CameraEntityFeature,
)
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import ReolinkChannelCoordinatorEntity, ReolinkChannelEntityDescription
from .util import ReolinkConfigEntry, ReolinkData, raise_translated_error

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ReolinkCameraEntityDescription(
    CameraEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes camera entities for a camera channel."""

    stream: str
    enabled_default: Callable[[Host, int, int | None], bool] | None = None
    # a camera stream always comes from a single lens
    lens_entity: bool = True


CAMERA_ENTITIES = (
    ReolinkCameraEntityDescription(
        key="sub",
        stream="sub",
        translation_key="sub",
        supported=lambda api, ch, sub: (
            api.supported(ch, "stream", sub) and api.supported(ch, "sub", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="main",
        stream="main",
        translation_key="main",
        enabled_default=lambda api, ch, sub: not api.supported(ch, "sub", sub),
        supported=lambda api, ch, sub: (
            api.supported(ch, "stream", sub) and api.supported(ch, "main", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="snapshots_sub",
        stream="snapshots_sub",
        translation_key="snapshots_sub",
        enabled_default=lambda api, ch, sub: not api.supported(ch, "stream", sub),
        supported=lambda api, ch, sub: (
            api.supported(ch, "snapshot", sub) and api.supported(ch, "sub", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="snapshots",
        stream="snapshots_main",
        translation_key="snapshots_main",
        enabled_default=lambda api, ch, sub: (
            not api.supported(ch, "stream", sub) and not api.supported(ch, "sub", sub)
        ),
        supported=lambda api, ch, sub: (
            api.supported(ch, "snapshot", sub) and api.supported(ch, "main", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="ext",
        stream="ext",
        translation_key="ext",
        supported=lambda api, ch, sub: api.supported(ch, "ext_stream", sub),
        entity_registry_enabled_default=False,
    ),
    ReolinkCameraEntityDescription(
        key="autotrack_sub",
        stream="telephoto_sub",
        translation_key="telephoto_sub",
        supported=lambda api, ch, sub: (
            api.supported(ch, "autotrack_stream", sub) and api.supported(ch, "sub", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="autotrack_main",
        stream="telephoto_main",
        translation_key="telephoto_main",
        enabled_default=lambda api, ch, sub: not api.supported(ch, "sub", sub),
        supported=lambda api, ch, sub: (
            api.supported(ch, "autotrack_stream", sub)
            and api.supported(ch, "main", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="autotrack_snapshots_sub",
        stream="autotrack_snapshots_sub",
        translation_key="telephoto_snapshots_sub",
        enabled_default=lambda api, ch, sub: not api.supported(ch, "stream", sub),
        supported=lambda api, ch, sub: (
            api.supported(ch, "autotrack_snapshot", sub)
            and api.supported(ch, "sub", sub)
        ),
    ),
    ReolinkCameraEntityDescription(
        key="autotrack_snapshots_main",
        stream="autotrack_snapshots_main",
        translation_key="telephoto_snapshots_main",
        enabled_default=lambda api, ch, sub: (
            not api.supported(ch, "stream", sub) and not api.supported(ch, "sub", sub)
        ),
        supported=lambda api, ch, sub: (
            api.supported(ch, "autotrack_snapshot", sub)
            and api.supported(ch, "main", sub)
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink IP Camera."""
    reolink_data: ReolinkData = config_entry.runtime_data

    entities: list[ReolinkCamera] = []
    for entity_description in CAMERA_ENTITIES:
        for channel in reolink_data.host.api.stream_channels:
            for sub_channel in reolink_data.host.api.sub_channels(channel):
                if not entity_description.supported(
                    reolink_data.host.api, channel, sub_channel
                ):
                    continue
                stream_url = await reolink_data.host.api.get_stream_source(
                    channel, sub_channel, entity_description.stream, False
                )
                if stream_url is None and "snapshots" not in entity_description.stream:
                    continue
                rtsp_stream = stream_url is not None and stream_url.startswith(
                    "rtsp://"
                )

                entities.append(
                    ReolinkCamera(
                        reolink_data,
                        channel,
                        sub_channel,
                        entity_description,
                        rtsp_stream,
                    )
                )

    async_add_entities(entities)


class ReolinkCamera(ReolinkChannelCoordinatorEntity, Camera):
    """An implementation of a Reolink IP camera."""

    entity_description: ReolinkCameraEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        entity_description: ReolinkCameraEntityDescription,
        rtsp_stream: bool = False,
    ) -> None:
        """Initialize Reolink camera stream."""
        self.entity_description = entity_description
        ReolinkChannelCoordinatorEntity.__init__(
            self, reolink_data, channel, sub_channel
        )
        Camera.__init__(self)

        if "snapshots" not in entity_description.stream:
            self._attr_supported_features = CameraEntityFeature.STREAM
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(
                two_way_audio=(
                    rtsp_stream
                    and self._host.api.supported(self._channel, "two_way_audio")
                )
            )

        if entity_description.enabled_default is not None:
            self._attr_entity_registry_enabled_default = (
                entity_description.enabled_default(
                    self._host.api, self._channel, self._sub_channel
                )
            )

    @override
    async def stream_source(self) -> str | None:
        """Return the source of the stream."""
        return await self._host.api.get_stream_source(
            self._channel, self._sub_channel, self.entity_description.stream
        )

    @raise_translated_error
    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        return await self._host.api.get_snapshot(
            self._channel, self._sub_channel, self.entity_description.stream
        )

    @raise_translated_error
    async def async_camera_image_past(self, timestamp: datetime) -> bytes:
        """Return a still image from a past recording."""
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=dt_util.get_default_time_zone())
        if (camera_tz := self._host.api.timezone()) is not None:
            timestamp = timestamp.astimezone(camera_tz)

        return await self._host.api.baichuan.snapshot_past(
            self._channel,
            timestamp,
            self.entity_description.stream,
            get_ffmpeg_manager(self.hass).binary,
            sub_channel=self._sub_channel,
        )
