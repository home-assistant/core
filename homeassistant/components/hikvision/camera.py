"""Support for Hikvision cameras."""

import asyncio
from dataclasses import replace
from typing import override

from pyhik.hikvision import VideoChannel

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HikvisionConfigEntry, HikvisionData
from .const import DOMAIN, SIGNAL_CREDENTIALS_REJECTED
from .entity import HikvisionEntity

PARALLEL_UPDATES = 0
RTSP_PORT = 554

STREAM_TYPE_MAIN = 1
STREAM_TYPE_SUB = 2


class _LoginRejected(Exception):
    """The device rejected the credentials before a request could be sent."""


def _login_rejected(data: HikvisionData) -> bool:
    """Return whether the credentials must not be sent: the device rejected them.

    The event stream is refused them in its thread, before the entry is told.
    """
    return data.login_rejected or data.camera.stream_auth_failed


def _login_rejected_error() -> HomeAssistantError:
    """Return the error for a request not sent: another failed login could lock the account."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Hikvision cameras from a config entry."""
    data = entry.runtime_data

    if data.channels:
        # NVR with video channels from get_video_channels()
        channels = [channel for channel in data.channels.values() if channel.enabled]
    else:
        # Single camera - create a default VideoChannel
        channels = [VideoChannel(id=1, name=data.device_name, enabled=True)]

    entities: list[HikvisionCamera] = []
    for channel in channels:
        entities.append(HikvisionCamera(hass, entry, channel))
        # Disabled by default: not every channel has a substream
        entities.append(
            HikvisionCamera(hass, entry, channel, stream_type=STREAM_TYPE_SUB)
        )
    async_add_entities(entities)


class HikvisionCamera(HikvisionEntity, Camera):
    """Representation of a Hikvision camera."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HikvisionConfigEntry,
        channel: VideoChannel,
        stream_type: int = STREAM_TYPE_MAIN,
    ) -> None:
        """Initialize the camera."""
        super().__init__(hass, entry, channel.id)
        self._entry_id = entry.entry_id
        # One refresh of the WebRTC providers at a time: see async_refresh_providers.
        self._providers_lock = asyncio.Lock()
        self._video_channel = channel
        self._stream_type = stream_type
        if stream_type == STREAM_TYPE_MAIN:
            # The main stream is named after its device
            self._attr_name = None

        # Build unique ID (unique per platform per integration)
        self._attr_unique_id = f"{self._data.device_id}_{channel.id}"

        # No pyhik event is routed here; the registration exists so the
        # camera is told when the event stream connects or drops.
        self._callback_id = f"{self._data.stream_id}.camera.{channel.id}"

        if stream_type == STREAM_TYPE_SUB:
            self._attr_translation_key = "substream"
            self._attr_entity_registry_enabled_default = False
            self._attr_unique_id += "_substream"
            self._callback_id += ".substream"

    @override
    async def async_added_to_hass(self) -> None:
        """Stop the video stream once the device rejects the credentials."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CREDENTIALS_REJECTED.format(self._entry_id),
                self._async_credentials_rejected,
            )
        )
        # Core registers the camera with its WebRTC provider before this hook: a
        # rejection that came meanwhile was signalled before the listener existed.
        if self._data.login_rejected:
            await self._async_credentials_rejected()

    async def _async_credentials_rejected(self) -> None:
        """Stop the video: it would keep logging in with the rejected password.

        Repeated failed logins can lock the account. The reload that applies new
        credentials makes new camera entities.
        """
        if (stream := self.stream) is not None:
            self.stream = None
            # Stream.stop() leaves the worker of a preloaded stream running. A copy
            # of its settings without preloading stops it, and keeps the user's
            # choice for the next camera entity.
            stream.dynamic_stream_settings = replace(
                stream.dynamic_stream_settings, preload_stream=False
            )
            await stream.stop()
        # stream_source() gives none now: that unregisters the WebRTC provider,
        # such as go2rtc, which closes its sessions and stops preloading.
        await self.async_refresh_providers()

    @override
    async def async_refresh_providers(self, *, write_state: bool = True) -> None:
        """Choose the WebRTC provider for the camera, one refresh at a time.

        A refresh only assigns the provider once it has registered the camera with
        it, which can take a while (go2rtc then starts preloading). The refresh of a
        rejection that came meanwhile would still find no provider, and leave the
        one registered with the rejected credentials: it waits for that one first.
        """
        async with self._providers_lock:
            await super().async_refresh_providers(write_state=write_state)

    @override
    async def async_internal_will_remove_from_hass(self) -> None:
        """Let a refresh of the providers end first, such as the one of a rejection.

        The removal unregisters the provider itself. Without waiting, the camera a
        reload adds could be registered while the old unregistration still runs,
        and have its preloading stopped once that one ends. A refresh that comes
        after the removal finds no provider left to change.
        """
        async with self._providers_lock:
            await super().async_internal_will_remove_from_hass()

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image from the camera."""
        data = self._data
        camera = self._camera
        channel = self._video_channel.id

        def _get_snapshot() -> bytes | None:
            # Checked again when the job runs: the credentials can be rejected
            # while it waits for a worker.
            if _login_rejected(data):
                raise _LoginRejected
            return camera.get_snapshot(channel)

        if _login_rejected(data):
            raise _login_rejected_error()
        try:
            return await self.hass.async_add_executor_job(_get_snapshot)
        except _LoginRejected:
            raise _login_rejected_error() from None
        except Exception as err:
            raise HomeAssistantError(
                f"Error getting image from {self._video_channel.name}: {err}"
            ) from err

    @override
    async def stream_source(self) -> str | None:
        """Return the stream source URL; none once the credentials were rejected."""
        if _login_rejected(self._data):
            return None
        return self._camera.get_stream_url(self._channel, stream_type=self._stream_type)
