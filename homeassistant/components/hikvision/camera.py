"""Support for Hikvision cameras."""

import asyncio
from collections.abc import Callable, Coroutine
from contextvars import ContextVar
from dataclasses import replace
from functools import partial
import logging
from typing import Any, Protocol, override

from pyhik.hikvision import VideoChannel
from yarl import URL

from homeassistant.components.camera import (
    DOMAIN as CAMERA_DOMAIN,
    Camera,
    CameraEntityFeature,
    CameraWebRTCProvider,
    WebRTCSendMessage,
    get_camera_from_entity_id,
)
from homeassistant.components.stream import Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.async_ import wait_shared_future
from homeassistant.util.hass_dict import HassKey

from . import HikvisionConfigEntry, HikvisionData
from .const import DOMAIN, SIGNAL_CREDENTIALS_REJECTED, SOURCE_USERS_TIMEOUT
from .coordinator import async_stop_later
from .entity import HikvisionEntity
from .tasks import async_complete

PARALLEL_UPDATES = 0
RTSP_PORT = 554

STREAM_TYPE_MAIN = 1
STREAM_TYPE_SUB = 2

# Set while the camera creates its stream: see stream_source.
_CREATING_STREAM: ContextVar[bool] = ContextVar(
    "hikvision_creating_stream", default=False
)
# Set while the camera tells a provider again it is registered: see stream_source.
_REGISTERING_AGAIN: ContextVar[bool] = ContextVar(
    "hikvision_registering_again", default=False
)

_LOGGER = logging.getLogger(__name__)

# The picture request under way for each channel of an entry, by the entry's ID
# and the channel: also one a camera that a reload removed still waits for.
_SNAPSHOTS_UNDER_WAY: HassKey[dict[tuple[str, int], asyncio.Future[Any]]] = HassKey(
    f"{DOMAIN}_snapshots_under_way"
)


class _LoginRejected(Exception):
    """The device rejected the credentials before a request could be sent."""


def _refused_error(data: HikvisionData) -> HomeAssistantError:
    """Return the error for a snapshot not sent with the setup's credentials."""
    if data.connection_retired:
        # Not rejected: replaced while the entry could not be unloaded.
        return HomeAssistantError(
            translation_domain=DOMAIN, translation_key="restart_required"
        )
    return _login_rejected_error()


def _login_rejected(data: HikvisionData) -> bool:
    """Return whether the credentials must not be sent: the device rejected them.

    The event stream, or a request, is refused them in its thread, before the entry
    is told.
    """
    return (
        data.login_rejected
        or data.rejected_in_a_worker
        or data.camera.stream_auth_failed
    )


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
        snapshot = _SharedSnapshot(hass, entry.entry_id, data, channel.id)
        entities.append(HikvisionCamera(hass, entry, channel, snapshot))
        # Disabled by default: not every channel has a substream
        entities.append(
            HikvisionCamera(hass, entry, channel, snapshot, stream_type=STREAM_TYPE_SUB)
        )
    async_add_entities(entities)


class _SharedSnapshot:
    """The snapshot of a channel, shared by its main stream and substream cameras.

    pyHik takes the picture from the main stream for both. The device refuses a
    second picture request while it answers one, with a 503: a request that comes
    while one is sent waits for it, and gets the same picture.
    """

    def __init__(
        self, hass: HomeAssistant, entry_id: str, data: HikvisionData, channel: int
    ) -> None:
        """Initialize the snapshot of a channel."""
        self._hass = hass
        self._key = (entry_id, channel)
        self._data = data
        self._channel = channel
        self._pending: asyncio.Future[bytes | None] | None = None
        # Whether each camera that shares it is being removed.
        self._removed: list[Callable[[], bool]] = []

    def add_camera(self, removed: Callable[[], bool]) -> None:
        """Share the snapshot with a camera, which tells whether it is removed."""
        self._removed.append(removed)

    async def async_get(self) -> bytes | None:
        """Return a picture, from the request being sent if there is one."""
        under_way = self._hass.data.setdefault(_SNAPSHOTS_UNDER_WAY, {})
        while True:
            pending = self._pending
            # A request that ended is not reused, even before _ended has run: its
            # picture, or its error, is from before this call.
            if pending is not None and not pending.done():
                break
            if (earlier := under_way.get(self._key)) is not None and not earlier.done():
                # Sent for a camera a reload removed, which did not wait for it:
                # the device would refuse this one. Not its picture, taken with the
                # settings the reload replaced.
                await asyncio.wait((earlier,))
                continue
            pending = self._pending = self._hass.async_add_executor_job(self._get)
            pending.add_done_callback(self._ended)
            under_way[self._key] = pending
            break
        # Not awaited directly: a caller that is cancelled leaves the request to the
        # others, and an error no caller is left for is not reported.
        return await wait_shared_future(pending)

    def _get(self) -> bytes | None:
        """Take the picture, in the executor."""
        # Checked again when the job runs: the credentials can be rejected, or the
        # cameras removed by a reload with new settings, while it waits for a
        # worker.
        if _login_rejected(self._data):
            raise _LoginRejected
        # Nor once Home Assistant stops: it can cancel the request waited for
        # without stopping its worker, and the device refuses a second one.
        if self._hass.is_stopping or all(removed() for removed in self._removed):
            return None
        return self._data.camera.get_snapshot(self._channel)

    def _ended(self, pending: asyncio.Future[bytes | None]) -> None:
        """Let the next request be sent."""
        if self._pending is pending:
            # Not one started since.
            self._pending = None
        under_way = self._hass.data.get(_SNAPSHOTS_UNDER_WAY, {})
        if under_way.get(self._key) is pending:
            del under_way[self._key]
        if not pending.cancelled():
            # Retrieved, also when every caller was cancelled.
            pending.exception()


class _StreamOutput(Protocol):
    """An output of a stream, as the retirement ends it."""

    def cleanup(self) -> None:
        """Wake what waits for a segment, for good."""


async def _async_retire_stream(stream: Stream, outputs: list[_StreamOutput]) -> None:
    """Stop a video stream for good, and take the credentials out of it.

    A request that got the stream before can still start it, even twice (an HLS
    playlist request): it is stopped twice, and keeps no credentials to send.

    The outputs are those an earlier attempt found, which its stop dropped: kept
    by the camera, and added to, until an attempt succeeds.
    """
    # Stream.stop() leaves a preloaded worker running: a copy of the settings
    # without preloading stops it, and keeps the user's choice.
    stream.dynamic_stream_settings = replace(
        stream.dynamic_stream_settings, preload_stream=False
    )
    stream.update_source(str(URL(stream.source, encoded=True).with_user(None)))
    # Stream.stop() drops its outputs without ending them: what waits for a
    # segment, such as a recording, would wait for good. Kept for a stop tried
    # again, which no longer finds them.
    for _ in range(2):
        outputs.extend(
            output for output in stream.outputs().values() if output not in outputs
        )
        for output in outputs:
            output.cleanup()
        await stream.stop()
    # Again once the worker has joined: a segment it put late wakes what waits,
    # which then waits for the next one.
    for output in outputs:
        output.cleanup()
    # Not kept once ended: their idle timers hold the stream.
    outputs.clear()


class HikvisionCamera(HikvisionEntity, Camera):
    """Representation of a Hikvision camera."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HikvisionConfigEntry,
        channel: VideoChannel,
        snapshot: _SharedSnapshot,
        stream_type: int = STREAM_TYPE_MAIN,
    ) -> None:
        """Initialize the camera."""
        # Before Home Assistant sets the provider (see _webrtc_provider): the one
        # each task saw first, until it ends.
        self._current_provider: CameraWebRTCProvider | None = None
        self._seen_providers: dict[asyncio.Task[Any], CameraWebRTCProvider] = {}
        super().__init__(hass, entry, channel.id)
        self._entry_id = entry.entry_id
        self._providers_lock = asyncio.Lock()
        # Set before Home Assistant unregisters the provider: a later refresh must
        # not register the camera again.
        self._removed = False
        # The one stop of the video, and what it retries.
        self._video_stop: asyncio.Task[None] | None = None
        self._video_stop_failed = False
        self._video_stop_retrying = False
        self._retired: Stream | None = None
        self._retired_outputs: list[_StreamOutput] = []
        # The WebRTC offers under way, and those the camera cancelled.
        self._offers: set[asyncio.Task[Any]] = set()
        self._stopped_offers: set[asyncio.Task[Any]] = set()
        # What got the stream source, with its provider, until it ends.
        self._source_users: set[asyncio.Task[Any]] = set()
        self._source_providers: dict[asyncio.Task[Any], CameraWebRTCProvider] = {}
        self._late_users: set[asyncio.Task[Any]] = set()
        self._users_at_removal: list[asyncio.Task[Any]] = []
        self._refresh: asyncio.Task[Any] | None = None
        # Home Assistant forgets it as it unregisters the camera.
        self._provider: CameraWebRTCProvider | None = None
        # Wrapped, not overridden: a camera that overrides it has its own WebRTC
        # implementation, and Home Assistant then looks for no provider.
        self.async_handle_async_webrtc_offer = self._async_handle_offer  # type: ignore[method-assign]
        self._video_channel = channel
        self._snapshot = snapshot
        snapshot.add_camera(lambda: self._removed)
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
        """Record that the camera is being removed; stop its offers under way.

        Before Home Assistant unregisters its WebRTC provider, which closes the
        sessions: an offer that got the source would open its own after that.
        """
        self._removed = True
        self._async_cancel_offers()
        # Not once Home Assistant has unregistered the provider, which can take a
        # while: the worker would keep using the credentials meanwhile.
        self._async_begin_video_stop()
        current = asyncio.current_task()
        self._users_at_removal = [
            task for task in self._source_users if task is not current
        ]

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Tell the last provider again, before a reload's camera registers.

        It has the camera's ID with go2rtc, and what got the source can still
        enable the preloading after Home Assistant unregistered the provider.
        """
        await super().async_will_remove_from_hass()
        await self._async_end_offers()
        if users := self._users_at_removal:
            timeout: float = SOURCE_USERS_TIMEOUT
            if (deadline := self._data.source_users_deadline) is not None:
                # What is left of the unload's wait, shared by all its cameras.
                timeout = max(0, min(timeout, deadline - self.hass.loop.time()))
            await asyncio.wait(users, timeout=timeout)
            # Before the provider is told: one that ends meanwhile is undone again.
            self._late_users.update(task for task in users if not task.done())
        # Also once a refresh under way has ended.
        async with self._providers_lock:
            await self.async_unregister_last()
        # Home Assistant only unregisters the WebRTC provider: a preloaded stream
        # would keep running, with settings that a reload may have replaced.
        await self._async_stop_video()

    async def _async_credentials_rejected(self) -> None:
        """Stop the video: it would keep logging in with the rejected password.

        Repeated failed logins can lock the account. The reload that applies new
        credentials makes new camera entities.
        """
        # First: a stream start about to make a worker must find no credentials.
        self._async_begin_video_stop()
        # Together: stopping the worker can wait on the stream's lock.
        await async_complete(self._async_stop_video_and_unregister())

    async def _async_stop_video_and_unregister(self) -> None:
        """Stop the video and unregister the WebRTC provider, at once."""
        await asyncio.gather(self._async_stop_video(), self._async_unregister_webrtc())

    async def _async_unregister_webrtc(self) -> None:
        """Unregister the WebRTC provider, then again once what got the source ended.

        What got it, such as a change of the preload preference, can enable the
        preloading after the first unregistration. Not cancelled: it may be a task
        that goes on with other cameras.
        """
        offers = self._async_cancel_offers()
        current = asyncio.current_task()
        # Before the first unregistration: one can end while it runs.
        users = [task for task in self._source_users if task is not current]
        await self.async_refresh_providers()
        try:
            await self._async_unregister_rejected()
        except HomeAssistantError:
            # Until it works, as long as the camera is not removed.
            async_stop_later(
                self.hass,
                f"the WebRTC preloading of {self.entity_id}",
                partial(self._async_unregister_rejected, retry=True),
            )
        if offers:
            await asyncio.wait(offers)
        late: set[asyncio.Task[Any]] = set()
        if users:
            await asyncio.wait(users, timeout=SOURCE_USERS_TIMEOUT)
            # Before the provider is told: one that ends meanwhile is undone again.
            late = {task for task in users if not task.done()}
            self._late_users.update(late)
        if len(late) < len(users):
            # A camera a reload added meanwhile, as a removal waits less, has the
            # camera's ID with go2rtc: registered again after.
            await self._async_unregister_late()

    @callback
    def _async_source_user_done(self, task: asyncio.Task[Any]) -> None:
        """Forget what got the source; undo it if the camera stopped waiting for it.

        The provider is told again under the lock of the refreshes, taken at once:
        before a removal under way can finish, which then takes the lock.
        """
        self._source_users.discard(task)
        provider = self._source_providers.pop(task, None)
        if task not in self._late_users:
            if provider is not None:
                # A refresh may have replaced it, and nothing else tells it. Checked
                # under the lock: a refresh under way may not have assigned the new
                # provider yet.
                self.hass.async_create_task(
                    self._async_unregister_replaced(provider),
                    f"{DOMAIN} unregister replaced provider of {self.entity_id}",
                    eager_start=True,
                )
            return
        self._late_users.discard(task)
        self.hass.async_create_task(
            self._async_unregister_late(provider),
            f"{DOMAIN} unregister after {self.entity_id}",
            eager_start=True,
        )

    async def _async_unregister_late(
        self, provider: CameraWebRTCProvider | None = None
    ) -> None:
        """Tell the provider again the camera is unregistered.

        Also the one it had when it got the source, if a refresh replaced it since.
        A reload's camera, which has the camera's ID with go2rtc, is registered
        again after.
        """
        async with self._providers_lock:
            if provider is not None and provider is not self._provider:
                await self._async_unregister_or_later(provider)
            if self.async_replacement() is None:
                await self.async_unregister_last()
        # Also one added while the provider was told.
        if (replacement := self.async_replacement()) is not None:
            await replacement.async_register_again(self)

    async def _async_unregister_replaced(self, provider: CameraWebRTCProvider) -> None:
        """Tell a provider a refresh replaced that the camera is unregistered.

        The current one is registered again after: a reloaded go2rtc's old and new
        providers have the same server, which the old one's was taken from too.
        """
        async with self._providers_lock:
            if provider is not self._provider:
                await self._async_unregister_or_later(provider)
                await self._async_register_current(provider)

    async def async_register_again(self, old: HikvisionCamera) -> None:
        """Undo what the camera this one replaced did late, then register again.

        Under this camera's lock, which its registration under way holds: go2rtc
        takes this camera's source again, and preloads it. One not registered yet
        is registered with its source after this.
        """
        async with self._providers_lock:
            await old.async_unregister_last()
            if not self._removed:
                if (
                    provider := self.webrtc_provider
                ) is not None and not await self._async_register_with(provider):
                    self._async_register_later()
                return
        # Removed meanwhile, by another reload: the camera that replaced this one
        # may have registered while the provider was told, under the same ID.
        if (live := old.async_replacement()) is not None and live is not self:
            await live.async_register_again(old)

    async def async_unregister_last(self) -> None:
        """Tell the last provider the camera had that it is unregistered."""
        if (provider := self._provider) is not None:
            await self._async_unregister_or_later(provider)

    async def _async_unregister_or_later(self, provider: CameraWebRTCProvider) -> None:
        """Tell a provider the camera is unregistered, until it takes it.

        It would go on preloading with the camera's source.
        """
        if not await self._async_unregister_from(provider):
            async_stop_later(
                self.hass,
                f"the WebRTC preloading of {self.entity_id}",
                partial(self._async_unregister_again, provider),
            )

    async def _async_unregister_again(self, provider: CameraWebRTCProvider) -> None:
        """Tell a provider again the camera is unregistered; raise if it fails.

        A reload's camera, which has the camera's ID with go2rtc, is registered
        again after.
        """
        async with self._providers_lock:
            if provider is self.webrtc_provider:
                # Active again: it has the camera's current registration.
                return
            if not await self._async_unregister_from(provider, retry=True):
                raise HomeAssistantError(
                    f"The WebRTC provider of {self.entity_id} did not unregister it"
                )
            await self._async_register_current(provider)
        if (replacement := self.async_replacement()) is not None:
            await replacement.async_register_or_later()

    async def _async_register_current(self, unregistered: CameraWebRTCProvider) -> None:
        """Register the live camera again with its provider, if another was told.

        The old provider of a reloaded go2rtc has the same server: the camera's ID
        was taken from the new one too. The caller holds the lock.
        """
        if (
            not self._removed
            and not self._data.login_rejected
            and not self._data.rejected_in_a_worker
            and (provider := self.webrtc_provider) is not None
            and provider is not unregistered
            and not await self._async_register_with(provider)
        ):
            self._async_register_later()

    async def async_register_or_later(self) -> None:
        """Register the camera again with its provider, until it takes it.

        go2rtc would not preload it meanwhile.
        """
        async with self._providers_lock:
            if (
                not self._removed
                and (provider := self.webrtc_provider) is not None
                and not await self._async_register_with(provider)
            ):
                self._async_register_later()

    @callback
    def _async_register_later(self) -> None:
        """Try the registration again later, until it works."""

        async def _async_register() -> None:
            async with self._providers_lock:
                if self._removed or (provider := self.webrtc_provider) is None:
                    return
                if not await self._async_register_with(provider, retry=True):
                    raise HomeAssistantError(
                        f"The WebRTC provider of {self.entity_id} did not register it"
                    )

        async_stop_later(
            self.hass, f"the WebRTC registration of {self.entity_id}", _async_register
        )

    @callback
    def async_replacement(self) -> HikvisionCamera | None:
        """Return the camera that took this one's place, as a reload adds it.

        By its unique ID, which go2rtc knows it by: it can have been renamed since.
        """
        if (
            self.unique_id is None
            or (
                entity_id := er.async_get(self.hass).async_get_entity_id(
                    CAMERA_DOMAIN, DOMAIN, self.unique_id
                )
            )
            is None
        ):
            return None
        try:
            camera = get_camera_from_entity_id(self.hass, entity_id)
        except HomeAssistantError:
            return None
        if isinstance(camera, HikvisionCamera) and camera is not self:
            return camera
        return None

    async def _async_register_with(
        self, provider: CameraWebRTCProvider, *, retry: bool = False
    ) -> bool:
        """Tell a provider the camera is registered again, as Home Assistant does.

        Not once Home Assistant began to stop: the retries of the stop run then, and
        an external go2rtc server would preload again after it exits. Nothing to
        try again either.
        """
        if self.hass.is_stopping:
            return True
        token = _REGISTERING_AGAIN.set(True)
        try:
            return await self._async_call_provider(
                provider.async_register_camera(self), "registering", retry=retry
            )
        finally:
            _REGISTERING_AGAIN.reset(token)

    async def _async_unregister_from(
        self, provider: CameraWebRTCProvider, *, retry: bool = False
    ) -> bool:
        """Tell a provider the camera is unregistered, as Home Assistant does."""
        return await self._async_call_provider(
            provider.async_unregister_camera(self), "unregistering", retry=retry
        )

    async def _async_unregister_rejected(self, *, retry: bool = False) -> None:
        """Tell the last provider again the camera is unregistered; raise if it fails.

        Home Assistant logs an unregistration that fails, and forgets the provider
        all the same: go2rtc would go on preloading with the rejected password.
        Not once the camera is removed: the removal tells it, and the camera of a
        reload may have its ID with go2rtc.
        """
        async with self._providers_lock:
            if self._removed or (provider := self._provider) is None:
                return
            if not await self._async_unregister_from(provider, retry=retry):
                raise HomeAssistantError(
                    f"The WebRTC provider of {self.entity_id} did not unregister it"
                )

    async def _async_call_provider(
        self, call: Coroutine[Any, Any, None], action: str, *, retry: bool = False
    ) -> bool:
        """Wait for a call to a WebRTC provider; return whether it worked.

        An error is logged, not passed on. Without its message: go2rtc's can hold
        the stream source, with the password. Only debugged for a retry: the first
        failure was logged, and go2rtc may stay away for long.
        """
        try:
            await call
        except Exception as err:  # noqa: BLE001
            _LOGGER.log(
                logging.DEBUG if retry else logging.ERROR,
                "Error %s WebRTC provider for %s: %s",
                action,
                self.entity_id,
                type(err).__name__,
            )
            return False
        return True

    @callback
    def _async_keep_provider(self) -> None:
        """Keep the WebRTC provider the camera is registered with, if any."""
        if (provider := self.webrtc_provider) is not None:
            self._provider = provider

    async def _async_handle_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Pass a WebRTC offer to the provider, as one that can be stopped."""
        task = asyncio.current_task()
        if task is not None:
            self._offers.add(task)
        try:
            await super().async_handle_async_webrtc_offer(
                offer_sdp, session_id, send_message
            )
        except asyncio.CancelledError:
            if (
                task is None
                or task not in self._stopped_offers
                # Cancelled by something else too.
                or task.uncancel() > 0
            ):
                raise
            # Stopped by the camera: the client is told, as it waits for an answer.
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="webrtc_offer_stopped"
            ) from None
        finally:
            self._offers.discard(task)
            self._stopped_offers.discard(task)

    @callback
    def _async_cancel_offers(self) -> list[asyncio.Task[Any]]:
        """Cancel the WebRTC offers under way, once each; return them."""
        offers = list(self._offers)
        for offer in offers:
            if not offer.cancelling():
                self._stopped_offers.add(offer)
                offer.cancel()
        return offers

    async def _async_end_offers(self) -> None:
        """Cancel the WebRTC offers under way, and wait for them to end.

        An offer gets the stream source, then can wait on go2rtc, and only then open
        its session: after the unregistration that closes the sessions, with the
        rejected credentials or the replaced settings.
        """
        if offers := self._async_cancel_offers():
            await asyncio.wait(offers)

    @callback
    def _async_begin_video_stop(self) -> asyncio.Task[None] | None:
        """Start the stop of the video stream, once; return it.

        Eager: the credentials are out of the stream's source when this returns.
        """
        if (stream := self.stream) is not None:
            self.stream = None
            self._retired = stream
            self._video_stop = self._async_start_retirement(stream)
        elif (
            self._retired is not None
            and self._video_stop is not None
            and self._video_stop.done()
            and (self._video_stop_failed or self._video_stop.cancelled())
        ):
            # The last stop failed, or was cancelled from within: tried again, as by
            # the removal after a rejection.
            self._video_stop = self._async_start_retirement(self._retired)
        return self._video_stop

    @callback
    def _async_start_retirement(self, stream: Stream) -> asyncio.Task[None]:
        """Start retiring the stream, at once."""
        self._video_stop_failed = False
        return self.hass.async_create_task(
            self._async_retire(stream), f"{DOMAIN} stop video", eager_start=True
        )

    async def _async_retire(self, stream: Stream) -> None:
        """Retire the stream; an error is logged, not passed on to what waits."""
        try:
            await _async_retire_stream(stream, self._retired_outputs)
        except Exception:
            # The next stop tries again.
            self._video_stop_failed = True
            _LOGGER.exception("Error stopping the video of %s", self.entity_id)

    async def _async_stop_video(self) -> None:
        """Stop the video stream for good, or wait for the stop under way.

        One stop, which a removal waits for too: a rejection may have started it,
        and a reload must not end before the old stream is stopped. It runs to its
        end even if this is cancelled, and the cancellation is passed on then.

        Started once more if it is cancelled from within: Home Assistant cancels the
        executor jobs when it stops, and the worker would keep running.
        """
        for attempt in range(2):
            if (video_stop := self._async_begin_video_stop()) is None:
                return
            try:
                await async_complete(video_stop)
            except asyncio.CancelledError:
                if attempt or not video_stop.cancelled() or self._retired is None:
                    raise
                restarted = self._video_stop
                if restarted is video_stop or restarted is None:
                    # Not started again by another caller that waited for it too.
                    restarted = self._video_stop = self._async_start_retirement(
                        self._retired
                    )
                if (current := asyncio.current_task()) and current.cancelling():
                    # This caller is cancelled too: passed on once the stop started
                    # again has ended, which logs its own error.
                    await async_complete(restarted)
                    raise
            else:
                # Started again by another caller that waited for the same stop:
                # followed to its end, or a reload could end with the worker running.
                while (
                    (latest := self._video_stop) is not None
                    and latest is not video_stop
                    and not latest.done()
                ):
                    video_stop = latest
                    await async_complete(latest)
                if self._video_stop_failed and not attempt:
                    # Failed while this waited for it: tried again, once.
                    continue
                if self._video_stop_failed:
                    # Then later, until it works: the worker would keep running.
                    self._async_stop_video_later()
                return

    @callback
    def _async_stop_video_later(self) -> None:
        """Try the stop of the video again later, until it works; one at a time."""
        if self._video_stop_retrying:
            return
        self._video_stop_retrying = True

        async def _async_stop_again() -> None:
            # Started again if the last one failed, or was cancelled from within.
            if (video_stop := self._async_begin_video_stop()) is not None:
                await async_complete(video_stop)
            if self._video_stop_failed:
                raise HomeAssistantError(f"The video of {self.entity_id} did not stop")
            self._video_stop_retrying = False

        async_stop_later(self.hass, f"the video of {self.entity_id}", _async_stop_again)

    @override
    async def async_refresh_providers(self, *, write_state: bool = True) -> None:
        """Choose the WebRTC provider for the camera, one refresh at a time.

        A rejection's refresh waits for the registration of a refresh that runs.
        """
        async with self._providers_lock:
            # With the lock held until the provider is assigned, even if the caller
            # is cancelled: go2rtc can preload once registered.
            await async_complete(self._async_refresh(write_state))

    async def _async_refresh(self, write_state: bool) -> None:
        """Refresh the providers, and undo a registration the removal missed."""
        self._refresh = asyncio.current_task()
        old = self._provider
        try:
            await super().async_refresh_providers(write_state=write_state)
            self._async_keep_provider()
            if (
                old is not None
                and (
                    (new := self.webrtc_provider) is not None
                    # The last one removed, from a camera that still has a stream.
                    or not (self._removed or self._data.login_rejected)
                )
                and new is not old
            ):
                # Home Assistant logs a failed unregistration, and goes on with the
                # new provider, or none: the old one would keep preloading. Told
                # again, then forgotten.
                self._provider = new
                await self._async_unregister_or_later(old)
                await self._async_register_current(old)
            if self._removed and self.webrtc_provider is not None:
                # Registered while the camera was being removed, after Home
                # Assistant looked for a provider to unregister: undone here, as
                # stream_source() gives none now.
                await super().async_refresh_providers(write_state=False)
        finally:
            self._refresh = None

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image from the camera."""
        if _login_rejected(self._data):
            raise _refused_error(self._data)
        try:
            return await self._snapshot.async_get()
        except _LoginRejected:
            raise _refused_error(self._data) from None
        except Exception as err:
            raise HomeAssistantError(
                f"Error getting image from {self._video_channel.name}: {err}"
            ) from err

    @override
    async def async_create_stream(self) -> Stream | None:
        """Create the stream, without waiting for its users on a removal.

        None once the credentials were rejected: the stream already made, which the
        retirement is to stop, would be started again with them.
        """
        if _login_rejected(self._data) or self._removed:
            return None
        token = _CREATING_STREAM.set(True)
        try:
            return await super().async_create_stream()
        finally:
            _CREATING_STREAM.reset(token)

    # An attribute of the base class, read by its final webrtc_provider property:
    # mypy takes the property for an override of a method, which @override cannot
    # mark.
    @property  # type: ignore[explicit-override]
    def _webrtc_provider(self) -> CameraWebRTCProvider | None:
        """Return the WebRTC provider; remember the first a task saw.

        What webrtc_provider gives, which cannot be overridden. Home Assistant
        tells the provider of a preference update with it, and the update can wait
        before it gets the source: if the provider is removed meanwhile, that one
        may still preload with it.
        """
        provider = self._current_provider
        if (
            provider is not None
            and (task := asyncio.current_task()) is not None
            and task not in self._seen_providers
        ):
            self._seen_providers[task] = provider
            task.add_done_callback(self._async_forget_seen_provider)
        return provider

    @_webrtc_provider.setter
    def _webrtc_provider(self, provider: CameraWebRTCProvider | None) -> None:
        """Set the WebRTC provider, as Home Assistant does."""
        self._current_provider = provider

    @callback
    def _async_forget_seen_provider(self, task: asyncio.Task[Any]) -> None:
        """Forget the provider a task saw, once it ended."""
        self._seen_providers.pop(task, None)

    @override
    async def stream_source(self) -> str | None:
        """Return the stream source URL.

        None once the credentials were refused, or the camera is being removed: a
        WebRTC provider registered with it would keep using it.
        """
        if _login_rejected(self._data) or self._removed:
            return None
        if (
            (task := asyncio.current_task()) is not None
            # It can be the task that runs the rejection, which waits for it.
            and task is not self._refresh
            # A stream can use it for long; it is stopped with the camera.
            and not _CREATING_STREAM.get()
            # Its end would register the camera again, at each end.
            and not _REGISTERING_AGAIN.get()
        ):
            self._source_users.add(task)
            # The one it was asked by, if the provider changed since.
            if (
                provider := self._seen_providers.get(task, self.webrtc_provider)
            ) is not None:
                self._source_providers[task] = provider
            task.add_done_callback(self._async_source_user_done)
        return self._camera.get_stream_url(self._channel, stream_type=self._stream_type)
