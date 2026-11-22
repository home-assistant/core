"""Support for Hikvision cameras."""

import asyncio
from dataclasses import replace
from typing import override

from pyhik.hikvision import VideoChannel
from yarl import URL

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import Stream
from homeassistant.core import HomeAssistant, callback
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


async def _async_retire_stream(stream: Stream) -> None:
    """Stop a video stream for good, and take the credentials out of it.

    Requests that got the stream before can still start it: one waiting on its lock
    to start it, an HLS playlist request that starts it a second time once that
    wait ends, and a request for its URL, which gives it a new token for more
    playlist requests. Nothing the camera gives can start it: it has no stream
    source any more.
    """
    # Stream.stop() leaves the worker of a preloaded stream running. A copy of its
    # settings without preloading stops it, and keeps the user's choice for the next
    # camera entity.
    stream.dynamic_stream_settings = replace(
        stream.dynamic_stream_settings, preload_stream=False
    )
    # Before anything that waits on the stream's lock can start it: a worker
    # started from now on sends no credentials, so it cannot log in with ones the
    # camera refuses. A running one restarts without them, until it is stopped.
    stream.update_source(str(URL(stream.source, encoded=True).with_user(None)))
    await stream.stop()
    # The second start of a playlist request is queued behind the stop by now:
    # stopping again, behind it, ends the worker it makes.
    await stream.stop()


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
        # Set as the camera is removed, before Home Assistant unregisters its
        # provider: a refresh that comes after must not register it again.
        self._removed = False
        # The stop of the video under way, or done: a removal waits for one that a
        # rejection started.
        self._video_stop: asyncio.Task[None] | None = None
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
    async def async_prepare_to_add_to_hass(self) -> None:
        """Be told of a removal from the start, also one during the first registration.

        Home Assistant registers the camera with its WebRTC provider before
        async_added_to_hass: the camera can be removed, or disabled, meanwhile.
        """
        await super().async_prepare_to_add_to_hass()
        self.async_on_remove(self._async_removed)

    @override
    async def async_added_to_hass(self) -> None:
        """Stop the video stream once the device rejects the credentials."""
        if self._removed:
            # Removed during its first registration: Home Assistant still calls
            # this, after the removal callbacks ran, which would not undo anything
            # subscribed now.
            return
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

    @callback
    def _async_removed(self) -> None:
        """Record that the camera is being removed."""
        self._removed = True

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Let a refresh of the providers under way end first.

        Home Assistant has just unregistered the provider it found, but a refresh
        under way may still be registering the camera, or unregistering it after a
        rejection. It ends here, undoing a registration, before the removal does:
        the camera a reload adds shares the camera's ID with go2rtc, and must not
        be registered before that, or the old refresh would stop its preloading.
        """
        await super().async_will_remove_from_hass()
        async with self._providers_lock:
            pass
        # Home Assistant only unregisters the WebRTC provider: a preloaded stream
        # would keep running, with settings that a reload may have replaced.
        await self._async_stop_video()

    async def _async_credentials_rejected(self) -> None:
        """Stop the video: it would keep logging in with the rejected password.

        Repeated failed logins can lock the account. The reload that applies new
        credentials makes new camera entities.
        """
        # Started before anything else can run: a start of the stream that was
        # about to make a worker must find its source without the credentials.
        self._async_begin_video_stop()
        # Then both at once: stopping the HLS worker can wait on the stream's lock
        # and on its thread, and go2rtc must not keep its sessions meanwhile.
        # stream_source() gives none now: the refresh unregisters the WebRTC
        # provider, which closes its sessions and stops preloading.
        await asyncio.gather(self._async_stop_video(), self.async_refresh_providers())

    @callback
    def _async_begin_video_stop(self) -> asyncio.Task[None] | None:
        """Start the stop of the video stream, once; return it.

        Eager: the credentials are out of the stream's source when this returns.
        """
        if (stream := self.stream) is not None:
            self.stream = None
            self._video_stop = self.hass.async_create_task(
                _async_retire_stream(stream), f"{DOMAIN} stop video", eager_start=True
            )
        return self._video_stop

    async def _async_stop_video(self) -> None:
        """Stop the video stream for good, or wait for the stop under way.

        One stop, which a removal waits for too: a rejection may have started it,
        and a reload must not end before the old stream is stopped. It runs to its
        end even if this is cancelled.
        """
        if (video_stop := self._async_begin_video_stop()) is not None:
            await asyncio.shield(video_stop)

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
            if self._removed and self.webrtc_provider is not None:
                # Registered while the camera was being removed, after Home
                # Assistant looked for a provider to unregister: undone here, as
                # stream_source() gives none now.
                await super().async_refresh_providers(write_state=False)

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image from the camera."""
        data = self._data
        camera = self._camera
        channel = self._video_channel.id

        def _get_snapshot() -> bytes | None:
            # Checked again when the job runs: the credentials can be rejected, or
            # the camera removed by a reload with new settings, while it waits for
            # a worker.
            if _login_rejected(data):
                raise _LoginRejected
            if self._removed:
                return None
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
        """Return the stream source URL.

        None once the credentials were rejected, or the camera is being removed: a
        WebRTC provider registered with it would keep using it.
        """
        if _login_rejected(self._data) or self._removed:
            return None
        return self._camera.get_stream_url(self._channel, stream_type=self._stream_type)
