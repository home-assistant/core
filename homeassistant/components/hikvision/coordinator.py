"""Coordinator for the image settings of a Hikvision camera."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import TYPE_CHECKING, Any, override

from pyhik.image import PRIVILEGE_SUB_STATUSES, ImageSetting, ImageWriteResult
from pyhik.isapi import (
    DETECTIONS,
    Holiday,
    ISAPIAuthError,
    ISAPIClient,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
)

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_NAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Context, Event, HassJob, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.translation import async_get_cached_translations
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.async_ import create_eager_task
from homeassistant.util.hass_dict import HassKey

from .const import (
    ATTR_MESSAGE,
    DOMAIN,
    EVENT_IMAGE_SETTING_CHANGED,
    IMAGE_SELECT_SETTINGS,
    IMAGE_SWITCH_SETTINGS,
    SIGNAL_CREDENTIALS_REJECTED,
)
from .tasks import async_complete, async_run_to_end

if TYPE_CHECKING:
    from . import HikvisionConfigEntry, HikvisionData

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=30)
# Seconds before a failed stop that nothing else would try again is tried again.
STOP_RETRY_INTERVAL = 30
# How often to look whether a form of the entry, which keeps Home Assistant from
# asking for new credentials, has been closed
REAUTH_RETRY_INTERVAL = timedelta(minutes=1)


@dataclass(slots=True)
class _ReauthWait:
    """The wait of an entry to ask for new credentials once its forms are closed."""

    cancel: Callable[[], None]
    # The last setup whose credentials the device refused, None if it refused them
    # before the setup had its runtime data, and the settings it refused.
    data: HikvisionData | None
    refused: dict[str, object]


# The wait of each entry: one at a time, whichever setup started it.
_REAUTH_WAITS: HassKey[dict[str, _ReauthWait]] = HassKey(f"{DOMAIN}_reauth_waits")
# The alarm inputs and outputs, and the holiday mode, of the device: one request
# for each, so less often than the image settings.
DEVICE_SCAN_INTERVAL = timedelta(minutes=1)
# The cameras of an NVR share one client and one lock, so they are polled one after
# the other. A slower poll keeps a write from waiting behind dozens of reads.
NVR_SCAN_INTERVAL = timedelta(minutes=5)

# The codes of a refusal because highlight compensation cannot be on together with
# WDR or defog, and for each message the settings whose turning on it explains
# (see _conflict_key).
_CONFLICT_KEYS = {
    "WDROrDehazeMutexHLC": (
        "image_setting_conflict_wdr",
        frozenset({"hlc/enabled", "hlc/hlcmode"}),
    ),
    "HLCMutexWDROrDehaze": (
        "image_setting_conflict_hlc",
        frozenset({"wdr/mode", "dehaze/dehazemode"}),
    ),
}
# The sub status of a change the camera made, but that only takes effect once it
# restarts, such as the power line frequency.
REBOOT_REQUIRED = "rebootRequired"
# What the camera writes to turn one of them off: the flag, or the mode.
_OFF_VALUES = frozenset({"false", "close", "off"})

# The platform and translation key of each known setting, by its lowercase path:
# what names a setting that has no entity in the logbook, rather than its path.
# A select over a switch, for a path that is either: the camera's mode with its
# flag is shown as the select.
_KNOWN_SETTINGS: dict[str, tuple[str, str]] = {
    **{s.path.lower(): ("switch", s.key) for s in IMAGE_SWITCH_SETTINGS},
    **{s.path.lower(): ("select", s.key) for s in IMAGE_SELECT_SETTINGS},
}


def _conflict_key(sub_status: str | None, writes: dict[str, str]) -> str | None:
    """Return the message for a conflict the writes ran into, if one fits.

    Firmware does not agree on which of the two codes it sends: the message is
    chosen from the setting that was turned on, whichever code came with it.
    """
    if sub_status not in _CONFLICT_KEYS:
        return None
    for key, paths in _CONFLICT_KEYS.values():
        if any(
            path.lower() in paths and value.lower() not in _OFF_VALUES
            for path, value in writes.items()
        ):
            return key
    return None


@callback
def async_start_reauth(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    connection: dict[str, object] | None = None,
) -> None:
    """Ask for new credentials, as soon as Home Assistant can.

    Home Assistant does not start a reauthentication while another flow of the entry
    is open, a form to reconfigure it for example. If that form is closed without a
    change, nothing would ask again, and the entry would stay stopped with the
    rejected password. So this asks again, once no such form is open. Saving the
    form reloads the entry, and unloading it, removing or disabling it, a setup that
    loads it again, or Home Assistant stopping, ends this. A setup that fails does
    not: the entry stays stopped.

    Not while the entry is unloading: an unload that succeeds ends this, and one
    that fails leaves the entry stopped, so it still asks then. Nor once new
    settings were saved, credentials or where and how the device is reached: Home
    Assistant has ended the reauthentication flows for them, and the unload of the
    reload that applies them may fail. One wait at a time, ended once the prompt
    opens: a closed prompt is not brought back. A setup that is refused while a
    wait goes on, kept by one that failed, takes it over: the wait is then for its
    settings, and ends with it.

    ``connection`` is given by a setup refused before it has its runtime data: the
    settings it connected with.

    Nothing once the entry was removed: Home Assistant no longer knows it.
    """
    if entry_removed(hass, entry):
        return
    entry.async_start_reauth(hass)
    data = entry.runtime_data if connection is None else None
    # The settings the device refused.
    refused = dict(data.connection if data is not None else connection or {})
    # By entry, not in its runtime data: a wait kept by a failed setup is still the
    # one a later setup finds.
    waits = hass.data.setdefault(_REAUTH_WAITS, {})

    @callback
    def _async_stop() -> None:
        async_end_reauth_wait(hass, entry)

    if any(entry.async_get_active_flows(hass, {SOURCE_REAUTH})) or not any(
        entry.async_get_active_flows(hass, {SOURCE_RECONFIGURE})
    ):
        # Asked now, or already: a wait from before, for a form closed since, would
        # bring the prompt back once it is closed.
        _async_stop()
        return

    @callback
    def _async_unloaded() -> None:
        # A setup that fails, or is cancelled, cleans up too: the entry then stays
        # stopped, with no prompt while the form is open, so the wait goes on.
        if entry.state in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.SETUP_RETRY,
            ConfigEntryState.SETUP_ERROR,
        ):
            return
        _async_stop()

    if (wait := waits.get(entry.entry_id)) is not None:
        if wait.data is not data or wait.refused != refused:
            wait.data = data
            wait.refused = refused
            entry.async_on_unload(_async_unloaded)
        return

    @callback
    def _async_retry(_now: datetime) -> None:
        current = waits[entry.entry_id]
        if (
            hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.disabled_by is not None
            or entry.state is ConfigEntryState.NOT_LOADED
            or (
                entry.state is ConfigEntryState.LOADED
                and getattr(entry, "runtime_data", None) is not current.data
            )
        ):
            # Removed, disabled, unloaded, or set up again since: nothing to ask
            # for.
            _async_stop()
            return
        if any(entry.async_get_active_flows(hass, {SOURCE_RECONFIGURE})) or (
            # Its outcome decides: a setup that loads ends the wait at the next
            # check, one refused asks itself.
            entry.state
            in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.UNLOAD_IN_PROGRESS)
        ):
            return
        if all(entry.data.get(key) == value for key, value in current.refused.items()):
            entry.async_start_reauth(hass)
        _async_stop()

    waits[entry.entry_id] = _ReauthWait(
        async_track_time_interval(
            hass, _async_retry, REAUTH_RETRY_INTERVAL, cancel_on_shutdown=True
        ),
        data,
        refused,
    )
    entry.async_on_unload(_async_unloaded)


@callback
def async_end_reauth_wait(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """End the wait to ask for new credentials, as a flow that saved some does."""
    if (wait := hass.data.get(_REAUTH_WAITS, {}).pop(entry.entry_id, None)) is not None:
        wait.cancel()


async def async_stop_stream(hass: HomeAssistant, data: HikvisionData) -> None:
    """Stop the event stream of a setup, once.

    Several paths stop it (a rejected password, a failed setup, the unload, Home
    Assistant stopping), and they can overlap: they all wait for the same stop,
    which runs to its end even if one of them is cancelled. Only a stop that
    failed, or was cancelled before the disconnect could run, is tried again.
    """

    async def _async_disconnect() -> None:
        # Until the thread of the stream has really been joined.
        await async_run_to_end(hass, data.camera.disconnect)

    # Once more if cancelled from within: Home Assistant cancels the queued executor
    # jobs as it stops, and the stream thread would keep the process running.
    for attempt in range(2):
        task = data.stream_stop
        if task is None or not stream_stop_holds(data):
            task = data.stream_stop = create_eager_task(_async_disconnect())
        try:
            await async_complete(task)
        except asyncio.CancelledError:
            if attempt == 1 or not task.cancelled():
                raise
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                # This caller is cancelled too: passed on once the stop started
                # again has ended, by this caller or another.
                if (restarted := data.stream_stop) is task or restarted is None:
                    restarted = data.stream_stop = create_eager_task(
                        _async_disconnect()
                    )
                try:
                    await async_complete(restarted)
                except Exception:
                    _LOGGER.exception("Error stopping the event stream")
                raise
            continue
        return


@callback
def async_stop_later(
    hass: HomeAssistant, what: str, stop: Callable[[], Coroutine[Any, Any, None]]
) -> None:
    """Try a failed stop again, until it works, and once more as Home Assistant stops.

    Nothing else may try it before the restart, and the device may reject the
    credentials it still sends; an external go2rtc server goes on preloading after
    Home Assistant exits. Tries that overlap wait for the same stop of the stream.
    The caller logged the first failure: the next ones are only debugged.
    """
    stopping = False
    # The timed try under way: the stop waits for it, and tries again if it failed.
    attempt: asyncio.Task[bool] | None = None

    async def _async_try(when: str) -> bool:
        try:
            await async_complete(stop())
        except asyncio.CancelledError:
            if (current := asyncio.current_task()) is not None and current.cancelling():
                raise
            # Cancelled within, as the queued executor jobs are at shutdown: failed.
            _LOGGER.debug("Still unable to stop %s%s: cancelled", what, when)
            return False
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Still unable to stop %s%s: %s", what, when, err)
            return False
        return True

    if hass.is_stopping:
        # The stop event is gone: tried once more now, as Home Assistant waits for
        # the tasks it tracks.
        hass.async_create_task(_async_try(" as Home Assistant stops"))
        return

    async def _async_at_stop(_event: Event) -> None:
        nonlocal stopping
        stopping = True
        cancel_timer()
        if attempt is not None and await asyncio.shield(attempt):
            return
        await _async_try(" as Home Assistant stops")

    async def _async_try_again(_now: datetime) -> None:
        nonlocal attempt
        # The timer is not cancelled at shutdown: async_call_later's job is not the
        # HassJob that tells it to be. The stop listener tries it then.
        if hass.is_stopping or stopping:
            return
        # The stop listener stays while it runs: Home Assistant may begin to stop.
        attempt = create_eager_task(_async_try(""))
        if not await asyncio.shield(attempt) and not (hass.is_stopping or stopping):
            remove_listener()
            async_stop_later(hass, what, stop)
        elif not stopping:
            remove_listener()

    remove_listener = hass.bus.async_listen_once(
        EVENT_HOMEASSISTANT_STOP, _async_at_stop
    )
    cancel_timer = async_call_later(
        hass,
        STOP_RETRY_INTERVAL,
        HassJob(_async_try_again, cancel_on_shutdown=True),
    )


async def async_close_client(hass: HomeAssistant, close: Callable[[], None]) -> None:
    """Close an image settings client in a worker, once and to its end.

    Once more if the queued job was cancelled before it ran, as Home Assistant
    cancels the queued executor jobs when it stops. Not when the caller itself is
    cancelled: that is passed on.
    """
    try:
        await async_run_to_end(hass, close)
    except asyncio.CancelledError:
        if (current := asyncio.current_task()) is not None and current.cancelling():
            raise
        await async_run_to_end(hass, close)


class ClientCloser:
    """Close an image settings client once, to its end, whatever path asks first.

    A close that fails, or whose caller is cancelled while it closes, is tried
    again until it works: what asked, such as a failed setup, may not come back.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        name: str,
        client: ISAPIClient,
        lock: asyncio.Lock | None = None,
    ) -> None:
        """Initialize, with the lock that requests hold, if any."""
        self._hass = hass
        self._name = name
        self.client = client
        self.lock = lock
        self.closed = False
        # Set while a failed close is tried again: one retry at a time.
        self._retrying = False

    async def async_close(self) -> None:
        """Close the client; raise if it fails, and try again later."""
        try:
            await self._async_close_once()
        except BaseException:
            if not self.closed and not self._retrying:
                self._retrying = True
                async_stop_later(
                    self._hass,
                    f"the image settings client of {self._name}",
                    self._async_close_again,
                )
            raise

    async def _async_close_once(self) -> None:
        """Close the client unless it is closed, once no request is using it."""
        if self.lock is None:
            await self._async_close_if_open()
            return
        async with self.lock:
            await self._async_close_if_open()

    async def _async_close_if_open(self) -> None:
        if self.closed:
            return

        async def _async_close_now() -> None:
            await async_close_client(self._hass, self.client.close)
            # Only once closed: a close cancelled before it ran is owed.
            self.closed = True

        # The caller's cancellation is waited out.
        await async_complete(_async_close_now())

    async def _async_close_again(self) -> None:
        """Try a failed close again; raise if it fails once more."""
        await self._async_close_once()
        self._retrying = False


def run_marking_rejection[_T](
    data: HikvisionData, job: Callable[..., _T], *args: Any
) -> _T:
    """Run a request in a worker; a 401 is marked before the worker is released."""
    try:
        return job(*args)
    except ISAPIAuthError as err:
        if err.status_code == 401:
            data.rejected_in_a_worker = True
        raise


@callback
def entry_removed(hass: HomeAssistant, entry: HikvisionConfigEntry) -> bool:
    """Return whether the entry was removed: what still runs of it asks for nothing.

    Starting its reauthentication would fail, as Home Assistant no longer knows it.
    """
    return hass.config_entries.async_get_entry(entry.entry_id) is not entry


def stream_stop_holds(data: HikvisionData) -> bool:
    """Return whether the event stream is stopped, or being stopped.

    Not by a stop that failed, or was cancelled before the disconnect could run:
    the stream may still be running, and the next stop tries again.
    """
    task = data.stream_stop
    return task is not None and not (
        task.done() and (task.cancelled() or task.exception() is not None)
    )


@callback
def async_mark_login_rejected(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Record that the credentials of the entry's setup must not be sent again.

    The device rejected them, or the entry has others now that only a restart can
    apply. Before anything is awaited: what runs meanwhile, such as a snapshot,
    must not send them. The cameras are told, to stop their video.
    """
    data = entry.runtime_data
    if data.login_rejected:
        return
    data.login_rejected = True
    async_dispatcher_send(hass, SIGNAL_CREDENTIALS_REJECTED.format(entry.entry_id))


def log_credentials_rejected(entry: HikvisionConfigEntry) -> None:
    """Say that nothing is retried: the next request is the user's to make."""
    _LOGGER.warning(
        "%s rejected the username or password: nothing more is sent to it until "
        "it is reauthenticated",
        entry.title,
    )


class HikvisionImageClient(ClientCloser):
    """The image settings client of a setup, and what its coordinators share.

    A standalone camera has one coordinator. An NVR has one per attached camera,
    all reached with the same client and the same login.
    """

    lock: asyncio.Lock

    def __init__(self, hass: HomeAssistant, name: str, client: ISAPIClient) -> None:
        """Initialize, with a lock of its own."""
        # A write sends back the whole document it read: no other request between.
        super().__init__(hass, name, client, asyncio.Lock())
        # Set under the lock, for the life of this client.
        self.credentials_rejected = False
        # One poll waits for the lock at a time: a write that comes meanwhile goes
        # before the polls of the other cameras, which can each wait for a timeout.
        self.poll_turn = asyncio.Lock()

    async def async_send[_T](
        self,
        hass: HomeAssistant,
        entry: HikvisionConfigEntry,
        job: Callable[..., _T],
        *args: Any,
        on_result: Callable[[_T], Awaitable[None]] | None = None,
        on_error: Callable[[BaseException], Awaitable[None]] | None = None,
        deadline: float | None = None,
    ) -> _T:
        """Send a request to the device. The caller holds the lock.

        Checked again when a worker starts it, which a busy executor can delay: not
        sent once new settings were saved, or Home Assistant began to stop
        (ConnectionReplacedError), nor past the deadline (TimeoutError). Run to its end even if the caller is cancelled,
        which on_result or on_error are then given what it did. A 401 is recorded
        before the lock is released, in both cases: what waits for the lock must
        not send the rejected password again.
        """

        def _send(*job_args: Any) -> _T:
            if hass.is_stopping or connection_replaced(entry):
                raise ConnectionReplacedError
            if deadline is not None and hass.loop.time() >= deadline:
                # It would hold the client for another timeout of the device.
                raise TimeoutError
            # The stream may have had the password rejected after the caller
            # checked it, also during the setup, before the watch of the stream
            # deals with it.
            data = entry.runtime_data
            if (
                self.credentials_rejected
                or data.camera.stream_auth_failed
                # A 401 another worker got, as a retry's.
                or data.rejected_in_a_worker
            ):
                raise ISAPIAuthError("The device rejected the credentials", 401)
            return run_marking_rejection(data, job, *job_args)

        async def _async_failed(err: BaseException) -> None:
            self._async_record_rejection(hass, entry, err)
            if on_error is not None:
                await on_error(err)

        try:
            return await async_run_to_end(
                hass, _send, *args, on_error=_async_failed, on_result=on_result
            )
        except ISAPIAuthError as err:
            self._async_record_rejection(hass, entry, err)
            raise

    @callback
    def _async_record_rejection(
        self, hass: HomeAssistant, entry: HikvisionConfigEntry, err: BaseException
    ) -> None:
        """Record a 401: the device rejects the credentials, not just the request."""
        if isinstance(err, ISAPIAuthError) and err.status_code == 401:
            self.credentials_rejected = True
            async_mark_login_rejected(hass, entry)


def connection_replaced(entry: HikvisionConfigEntry) -> bool:
    """Return whether the entry no longer has the settings its setup connects with.

    Its credentials, or where and how it connects: a flow saved others, which only
    the reload that follows, or a restart after a failed unload, applies. Nothing
    more is sent with these meanwhile.
    """
    data = entry.runtime_data
    stored = entry.data
    return any(stored.get(key) != value for key, value in data.connection.items())


# What the stored value of a detection is kept under, next to the image settings:
# no image setting path has a colon.
_DETECTION_PREFIX = "detection:"


def detection_path(detection: str) -> str:
    """Return the key of a detection's stored value: "true" or "false"."""
    return f"{_DETECTION_PREFIX}{detection}"


# The stored values that are not image settings: their write errors do not speak of
# image settings.
_CONTROL_PREFIXES: tuple[str, ...] = (
    _DETECTION_PREFIX,
    "output:",
    "input:",
    "holiday:",
)
_CONTROL_ERRORS = {
    "image_settings_closed": "settings_closed",
    "image_setting_error": "setting_error",
    "image_setting_not_allowed": "setting_not_allowed",
    "image_setting_refused": "setting_refused",
}


def _write_error_key(path: str, key: str) -> str:
    """Return the translation key of a write error, for the value it was for."""
    if path.startswith(_CONTROL_PREFIXES):
        return _CONTROL_ERRORS.get(key, key)
    return key


def _describe(updates: dict[str, str]) -> str:
    """Return the settings of a write as the logs give them."""
    return ", ".join(f"{path} to {value}" for path, value in updates.items())


class ConnectionReplacedError(Exception):
    """New settings were saved, or Home Assistant began to stop, before it was sent."""


class HikvisionImageCoordinator(DataUpdateCoordinator[dict[str, str]]):
    """Poll the current image settings and write changes to the camera.

    A standalone camera has one coordinator (``channel`` is None). An NVR has one
    per attached camera, reached through the NVR's proxy endpoints, and they share
    its client.
    """

    config_entry: HikvisionConfigEntry
    # The messages of a poll that failed, or that came once the client was closed.
    _update_failed_key = "image_settings_update_failed"
    _closed_key = "image_settings_closed"

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HikvisionConfigEntry,
        client: ISAPIClient | HikvisionImageClient,
        settings: list[ImageSetting],
        channel: int | None = None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=(
                f"{DOMAIN} image settings"
                if channel is None
                else f"{DOMAIN} image settings channel {channel}"
            ),
            update_interval=SCAN_INTERVAL if channel is None else NVR_SCAN_INTERVAL,
        )
        self.shared = (
            client
            if isinstance(client, HikvisionImageClient)
            else HikvisionImageClient(hass, config_entry.title, client)
        )
        # Told of every refresh and write, without keeping the polling on as a
        # listener does: what is kept for the next setup.
        self.on_update: Callable[[], None] | None = None
        self.settings = settings
        self.channel = channel
        # What to pass to the client to reach this camera: nothing for a
        # standalone camera, the NVR's channel ID and its proxy for an attached one.
        self._target: dict[str, Any] = (
            {} if channel is None else {"channel": channel, "proxy": True}
        )
        # The video channel of the detections: a camera's own, or the NVR's
        # channel of an attached camera.
        self.detection_channel = 1 if channel is None else channel
        # The detections the camera has, found by the first poll: it answers the
        # others with "not supported", and they are not asked again until the entry
        # is set up again.
        self.detections: list[str] | None = None
        # The detections the first poll could not reach the camera for: read again
        # later, by the retry of the setup.
        self.unreached_detections: list[str] = []
        # Set while the image values cannot be read but the detections can.
        self._image_values_failed = False
        # The camera may spell a path in its values otherwise than in its
        # capabilities, which the entities and the writes use: the values are
        # stored under that spelling, so that each setting has one value.
        self._spellings: dict[str, str] = {}
        for setting in settings:
            for path in (setting.path, setting.linked_enabled_path):
                if path is not None:
                    self._spellings.setdefault(path.lower(), path)
        # The settings, in lowercase, that this setup made an entity for, with the
        # entity's platform and unique ID. Not what is left in the entity registry
        # from an earlier setup: a setting that is no longer accepted, or now has
        # an entity of another platform, may still have an entry there.
        self.setting_entities: set[tuple[str, str, str]] = set()
        # The entity this setup has added for a setting, by lowercase path, while it
        # is in Home Assistant. A disabled entity is not, nor one left in the
        # registry by an earlier setup.
        self.entity_ids: dict[str, str] = {}
        # Set by the unload before its first await, and cleared if it fails.
        self.unloading = False
        # The number of the refusal this deals with (see HikvisionData.refusals).
        self._refusal = 0

    @callback
    @override
    def async_update_listeners(self) -> None:
        """Update the listeners, and what is kept of the camera for the next setup."""
        super().async_update_listeners()
        if self.on_update is not None:
            self.on_update()

    @property
    def client(self) -> ISAPIClient:
        """Return the client, shared with the other cameras of an NVR."""
        return self.shared.client

    @property
    def lock(self) -> asyncio.Lock:
        """Return the lock of the client: one request at a time on it."""
        return self.shared.lock

    @property
    def credentials_rejected(self) -> bool:
        """Return whether the device rejected the password of this client.

        The cameras of an NVR share the login, so they share this too.
        """
        return self.shared.credentials_rejected

    @credentials_rejected.setter
    def credentials_rejected(self, rejected: bool) -> None:
        self.shared.credentials_rejected = rejected

    @property
    def closed(self) -> bool:
        """Return whether the client is closed."""
        return self.shared.closed

    @closed.setter
    def closed(self, closed: bool) -> None:
        self.shared.closed = closed

    @property
    def unique_id_prefix(self) -> str:
        """Return what the unique IDs of this camera's image entities start with."""
        return f"{self.device_unique_id_prefix}image_"

    @property
    def device_unique_id_prefix(self) -> str:
        """Return what the unique IDs of this camera's entities start with."""
        device_id = self.config_entry.runtime_data.device_id
        if self.channel is None:
            return f"{device_id}_"
        return f"{device_id}_{self.channel}_"

    @override
    async def _async_update_data(self) -> dict[str, str]:
        """Fetch the current values."""
        try:
            async with self.shared.poll_turn, self.lock:
                # A poll that was queued must not run once the entry is unloading,
                # nor raise ConfigEntryAuthFailed for a rejection found meanwhile:
                # that would start a reauthentication during the reload.
                if (
                    self.closed
                    or self._stopping
                    or entry_removed(self.hass, self.config_entry)
                ):
                    raise UpdateFailed(
                        translation_domain=DOMAIN, translation_key=self._closed_key
                    )
                if self.credentials_rejected:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    )
                return await self._async_read()
        except ISAPIError as err:
            if (
                isinstance(err, ISAPIAuthError)
                and err.status_code == 401
                # Unloading: the reload may bring new credentials.
                and not self._stopping
            ):
                try:
                    # Even if cancelled: a stopped stream must still get its reauth.
                    await async_complete(self._async_poll_rejected())
                except asyncio.CancelledError:
                    # No ConfigEntryAuthFailed stops the polls then: the next one
                    # would ask again for credentials once the prompt is dismissed.
                    if not self._stopping and not self._recovery_called_off:
                        await self.async_shutdown()
                    raise
                # Not once the settings were checked and saved meanwhile either.
                if not self._stopping and not self._recovery_called_off:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key=self._update_failed_key
            ) from err

    async def _async_read(self) -> dict[str, str]:
        """Read the current values. The caller holds the lock.

        A camera whose image settings could not be found has only its detections.
        """
        values: dict[str, str] = {}
        image_error: ISAPIError | None = None
        if self.settings:
            try:
                values = self._as_settings_spell(
                    await self._async_send(
                        partial(self.client.get_image_values, **self._target)
                    )
                )
            except ISAPIError as err:
                # A camera out of reach, or that rejects the password, answers no
                # detection either. Any other error is the image settings' own:
                # the detections are still read, or found first, and only the
                # image entities are unavailable.
                if isinstance(err, ISAPIConnectionError) or (
                    isinstance(err, ISAPIAuthError) and err.status_code == 401
                ):
                    raise
                image_error = err
        detections, detection_error = await self._async_read_detections()
        if not self.settings and not detections and detection_error is not None:
            # None of a camera's detections, all it has, could be read.
            raise detection_error
        if image_error is not None:
            if not detections:
                raise image_error
            if not self._image_values_failed:
                self._image_values_failed = True
                _LOGGER.info(
                    "%s: unable to read the image settings, the detections still "
                    "work: %s",
                    self._device_name,
                    image_error,
                )
        elif self._image_values_failed and values:
            self._image_values_failed = False
            _LOGGER.info("%s: the image settings can be read again", self._device_name)
        return values | detections

    async def _async_read_detections(
        self,
    ) -> tuple[dict[str, str], ISAPIError | None]:
        """Read which detections are on, and the last error. The caller holds the lock.

        A detection that cannot be read now has no value: its entity is unavailable
        until it can. A rejected password stops the poll, as for the image settings.
        Not while discovering: a detection that could not be read is not an error.
        """
        discovering = self.detections is None
        found: list[str] = []
        unreached: list[str] = []
        states: dict[str, str] = {}
        error: ISAPIError | None = None
        detections = list(DETECTIONS if self.detections is None else self.detections)
        for index, detection in enumerate(detections):
            if self.closed or self._stopping:
                # Unloading: the reload may bring new credentials, and the unload
                # waits for this poll.
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="image_settings_closed",
                )
            try:
                enabled = await self._async_send(
                    partial(
                        self.client.get_detection_enabled,
                        detection,
                        self.detection_channel,
                    )
                )
            except ISAPINotSupportedError as err:
                if err.status_code == 503:
                    # Busy: the camera has it, as for the errors below.
                    _LOGGER.debug(
                        "%s: unable to read %s: %s", self._device_name, detection, err
                    )
                    found.append(detection)
                    error = None if discovering else err
                continue
            except ISAPIAuthError as err:
                if err.status_code == 401:
                    raise
                # Not allowed for this user: as if the camera did not have it.
                _LOGGER.debug(
                    "%s: %s not allowed: %s", self._device_name, detection, err
                )
                continue
            except ISAPIConnectionError as err:
                # Out of reach: the next ones would each wait as long, holding the
                # lock of the client. Not asked this time: unavailable until the
                # next poll, or, while discovering, not known to be there and read
                # again later by the retry of the setup, which sets the entry up
                # again once the camera answers.
                _LOGGER.debug(
                    "%s: unable to reach for %s: %s", self._device_name, detection, err
                )
                (unreached if discovering else found).extend(detections[index:])
                error = None if discovering else err
                break
            except ISAPIError as err:
                # The camera has it, but did not answer now.
                _LOGGER.debug(
                    "%s: unable to read %s: %s", self._device_name, detection, err
                )
                found.append(detection)
                error = None if discovering else err
                continue
            found.append(detection)
            states[detection_path(detection)] = "true" if enabled else "false"
        if discovering:
            self.detections = found
            self.unreached_detections = unreached
        return states, error

    def _as_settings_spell(self, values: dict[str, str]) -> dict[str, str]:
        """Return the values with each path spelled as its setting spells it.

        A path no setting has is kept as the camera sends it. If the camera sends a
        path both ways, the setting's own spelling wins.
        """
        spelled: dict[str, str] = {}
        for path, value in values.items():
            key = self._spellings.get(path.lower(), path)
            if path == key or key not in spelled:
                spelled[key] = value
        return spelled

    @property
    def _stopping(self) -> bool:
        """Return whether this client is stopping, or its credentials were replaced.

        A 401 it gets then is about credentials a reload replaces: none are asked.
        """
        # Home Assistant stopping does not shut the coordinator down first.
        if self.hass.is_stopping or self.unloading or self._shutdown_requested:
            return True
        return self._connection_replaced

    @property
    def _recovery_called_off(self) -> bool:
        """Return whether a deferred rejection no longer needs dealing with.

        Home Assistant is stopping, or new credentials were saved: the reload that
        applies them makes a new client and a new stream. Or the same ones were
        checked with the device and saved: it takes them now.
        """
        return (
            self.hass.is_stopping
            or self._connection_replaced
            or entry_removed(self.hass, self.config_entry)
            # Heard before the settings were checked: not one heard after.
            or 0 < self._refusal <= self.config_entry.runtime_data.refusals_checked
        )

    @property
    def _connection_replaced(self) -> bool:
        """Return whether the entry no longer has the settings of this client."""
        return connection_replaced(self.config_entry)

    async def _async_send[_T](
        self,
        job: Callable[..., _T],
        *args: Any,
        on_result: Callable[[_T], Awaitable[None]] | None = None,
        on_error: Callable[[BaseException], Awaitable[None]] | None = None,
        deadline: float | None = None,
    ) -> _T:
        """Send a request to the camera. The caller holds the lock.

        See HikvisionImageClient.async_send: a request whose caller was cancelled
        that gets a 401 still stops what uses the password, and asks for another.
        """
        try:
            return await self.shared.async_send(
                self.hass,
                self.config_entry,
                job,
                *args,
                on_error=on_error or self._async_cancelled_request_failed,
                on_result=on_result,
                deadline=deadline,
            )
        except ConnectionReplacedError as err:
            # What the caller raises when it finds it before the request: a
            # restart once settings saved after a failed unload retired these.
            data = getattr(self.config_entry, "runtime_data", None)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=(
                    "restart_required"
                    if data is not None and data.connection_retired
                    else self._closed_key
                ),
            ) from err

    async def _async_cancelled_request_failed(self, err: BaseException) -> None:
        """Deal with the error of a request whose caller was cancelled."""
        if isinstance(err, ISAPIAuthError) and err.status_code == 401:
            await self._async_reject_credentials()

    async def _async_poll_rejected(self) -> None:
        """Stop the stream after a poll got a 401, and ask for new credentials.

        Raising ConfigEntryAuthFailed would do the rest too, but not if the poll is
        cancelled meanwhile: so the entities are made unavailable and the credentials
        asked for here. Asking twice opens a single flow. Numbered first: settings
        checked and saved while the stream stops call it off.
        """
        self._async_number_refusal()
        await self._async_stop_stream()
        # The unload may have begun while the stream was stopping.
        if not self._stopping and not self._recovery_called_off:
            await self._async_stop_the_others()
            # Published here too: a cancelled poll raises nothing.
            self._async_show_rejected()
            if not entry_removed(self.hass, self.config_entry):
                log_credentials_rejected(self.config_entry)
                async_start_reauth(self.hass, self.config_entry)

    @callback
    def _async_show_rejected(self) -> None:
        """Make the entities unavailable, with the rejection as the error."""
        self.async_show_error(
            ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        )

    @callback
    def async_show_error(self, err: Exception) -> None:
        """Make the entities unavailable, with this error.

        Also when the last refresh already failed: one that was cancelled records
        that without telling the entities.
        """
        failed_before = not self.last_update_success
        self.async_set_update_error(err)
        if failed_before:
            self.async_update_listeners()

    async def _async_reject_credentials(
        self,
        *,
        after_failed_unload: bool = False,
        stream_stop: asyncio.Task[None] | None = None,
    ) -> None:
        """Stop everything that would send the rejected password, and ask for one.

        Not left to the next poll, which would send it again. Once the coordinator is
        stopping, only recorded: new credentials may be on their way. After a failed
        unload, only Home Assistant stopping or replaced credentials call it off.
        """
        self.credentials_rejected = True
        self._async_number_refusal()
        async_mark_login_rejected(self.hass, self.config_entry)

        def _called_off() -> bool:
            if after_failed_unload:
                return self._recovery_called_off
            # Also settings checked and saved while the stream stopped.
            return self._stopping or self._recovery_called_off

        if _called_off():
            # The unload, or the reload, stops the stream right after.
            return
        await (stream_stop or self._async_stop_stream())
        if _called_off():
            # The unload began while the stream was stopping.
            return
        await self._async_stop_the_others()
        await self.async_shutdown()
        self._async_show_rejected()
        if not entry_removed(self.hass, self.config_entry):
            log_credentials_rejected(self.config_entry)
            async_start_reauth(self.hass, self.config_entry)

    @callback
    def _async_number_refusal(self, refusal: int | None = None) -> None:
        """Number the refusal being dealt with, unless it has its number.

        A new one once the settings were checked after the one before.
        """
        data = self.config_entry.runtime_data
        if refusal is not None:
            self._refusal = refusal
        elif not self._refusal or self._refusal <= data.refusals_checked:
            self._refusal = data.refusals = data.refusals + 1

    async def async_stream_rejected(
        self, *, after_failed_unload: bool = False, refusal: int | None = None
    ) -> None:
        """Deal with the event stream being refused the password of this client.

        The image settings use the same login: nothing sends it again, and new
        credentials are asked for. A request that is running ends first, as its
        result would make the entities available again.

        After a failed unload, which may have shut the coordinator down, as for
        a 401 that came during the unload (see async_unload_failed).
        """
        # Before the first await: a request waiting for the lock is refused.
        self.credentials_rejected = True
        # The one the stream heard: checked settings saved since call it off.
        self._async_number_refusal(refusal)
        # The stream at once: its retries go on sending the rejected password while
        # a poll or a write holds the lock, and can lock the account.
        stream_stop = create_eager_task(self._async_stop_stream())
        try:
            async with self.lock:
                pass
        finally:
            # Ended first, also if this caller is cancelled, as the lock is waited
            # for: what stops the stream must not be left running unawaited.
            await async_complete(stream_stop)
        if self._recovery_called_off:
            # Settings checked with the device were saved while it waited, as by a
            # reconfiguration: dealt with as a new refusal, it would ask again.
            return
        # Again: an unload may have failed meanwhile, and the request that ended
        # made the entities available again after it showed them rejected.
        await self._async_reject_credentials(
            after_failed_unload=after_failed_unload
            or self.config_entry.runtime_data.unload_failed,
            stream_stop=stream_stop,
        )

    async def _async_stop_the_others(self) -> None:
        """Stop the polling of the other cameras of an NVR, which share the login.

        They would send the rejected password again. The reload that applies new
        credentials starts them again.
        """
        for coordinator in self.config_entry.runtime_data.image_coordinators:
            if coordinator is self:
                continue
            await coordinator.async_shutdown()
            # Told even if its last refresh failed already: one that was cancelled
            # records that without telling the entities.
            coordinator.async_show_error(
                ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                )
            )

    async def async_unload_failed(self) -> None:
        """Carry on after an unload that failed, and left the entry loaded.

        A 401 that came while it was unloading was only recorded: what it calls for
        is done now. With credentials replaced meanwhile, only the stream is stopped,
        as the reload that would replace it failed with this unload.
        """
        self.unloading = False
        # Not _stopping: the unload may have shut the coordinator down before it
        # failed, with the stream still sending the rejected password.
        if not self.credentials_rejected or self.hass.is_stopping:
            return
        if self._connection_replaced:
            await async_complete(self._async_stop_stream())
            return
        await async_complete(self._async_reject_credentials(after_failed_unload=True))

    async def async_close(self) -> None:
        """Stop the polling and close the client, once no request is using it.

        A close that fails is tried again until it works, as for the setup's own
        client: what failed, such as a setup's clean-up, may not come back to it.
        """
        await self.async_shutdown()
        await self.shared.async_close()

    async def _async_stop_stream(self) -> None:
        """Stop the event stream, which would keep using the rejected password.

        Repeated attempts with a wrong password can lock the account. An error here
        does not stop the rest of the recovery: without new credentials the entry
        would stay stuck. The stop is tried again later, as polling no longer runs,
        and by the reload that applies them.
        """
        data = self.config_entry.runtime_data
        try:
            await async_stop_stream(self.hass, data)
        except Exception:
            _LOGGER.exception(
                "Error stopping the event stream after rejected credentials"
            )
            # This connection's: not a replacement a reload connected since.
            async_stop_later(
                self.hass,
                f"the event stream of {self.config_entry.title}",
                partial(async_stop_stream, self.hass, data),
            )

    async def async_diagnostics_request[_T](
        self, job: Callable[..., _T], *args: Any, deadline: float | None = None
    ) -> _T:
        """Send a request for the diagnostics, as a poll or a write is sent.

        One request at a time on the client, waited for to its end even if the
        download is cancelled, and not sent once this client is closing, or its
        credentials were rejected or replaced. Raises HomeAssistantError then.
        Nor past the deadline, which the wait for the client can reach: raises
        TimeoutError then.

        A 401 the job raises as an ISAPIAuthError is dealt with as for a write:
        the stream is stopped and new credentials are asked for.
        """
        lock = self.lock
        if deadline is None:
            await lock.acquire()
        else:
            # Only the wait for the client: a request sent keeps it to its end.
            async with asyncio.timeout_at(deadline):
                await lock.acquire()
        try:
            try:
                if self.closed or self.credentials_rejected or self._stopping:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="image_settings_closed",
                    )
                if deadline is not None and self.hass.loop.time() >= deadline:
                    raise TimeoutError
                # Checked again as a worker starts it: a busy executor can delay it.
                return await self._async_send(job, *args, deadline=deadline)
            finally:
                lock.release()
        except ISAPIAuthError as err:
            if err.status_code == 401:
                await async_complete(self._async_reject_credentials())
            raise

    async def async_read_values(self, deadline: float | None = None) -> dict[str, str]:
        """Read the current values for the diagnostics, spelled as a poll spells them.

        Sent as async_diagnostics_request sends a request, not past the deadline: the
        cached values are stale when no entity listens, as the coordinator does not
        poll then.
        """
        return self._as_settings_spell(
            await self.async_diagnostics_request(
                partial(self.client.get_image_values, **self._target),
                deadline=deadline,
            )
        )

    @property
    def _device_name(self) -> str:
        """Return the name of the camera, as the logs give it."""
        if self.channel is None:
            return self.config_entry.title
        return f"{self.config_entry.title} channel {self.channel}"

    async def async_set_setting(
        self, path: str, value: str, context: Context | None = None
    ) -> None:
        """Write one setting and update the stored values.

        The context is that of the action that asked for the change.
        """
        await self._async_write(
            partial(self.client.set_image_setting, **self._target),
            (path, value),
            path,
            {path: value},
            context,
        )

    async def async_set_linked_setting(
        self, setting: ImageSetting, value: str, context: Context | None = None
    ) -> None:
        """Write a mode that also controls an enabled flag, such as BLC."""
        off = (
            setting.off_value is not None and value.lower() == setting.off_value.lower()
        )
        # The off option that pyHik adds to a mode without one, such as the flip
        # direction, is not written: the camera only has its flag turned off.
        updates = {} if off and not setting.off_value_written else {setting.path: value}
        if setting.linked_enabled_path:
            updates[setting.linked_enabled_path] = "false" if off else "true"
        await self._async_write(
            partial(self.client.set_image_linked_setting, **self._target),
            (setting, value),
            setting.path,
            updates,
            context,
        )

    async def async_set_detection(
        self, detection: str, enabled: bool, context: Context | None = None
    ) -> None:
        """Turn a detection on or off, and update its stored value."""
        path = detection_path(detection)
        await self._async_write(
            partial(self.client.set_detection_enabled, channel=self.detection_channel),
            (detection, enabled),
            path,
            {path: "true" if enabled else "false"},
            context,
        )

    async def _async_write(
        self,
        method: Callable[..., ImageWriteResult],
        args: tuple[Any, ...],
        path: str,
        updates: dict[str, str],
        context: Context | None,
    ) -> None:
        """Send a write to the camera and store what it changed."""
        try:
            async with self.lock:
                # Gone once an unload worked: refused below, as closed.
                data = getattr(self.config_entry, "runtime_data", None)
                if data is not None and data.connection_retired:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="restart_required"
                    )
                if self.credentials_rejected:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    )
                # Also once a close failed: the client is no longer used.
                if (
                    self.closed
                    or self._shutdown_requested
                    or self.hass.is_stopping
                    or self._connection_replaced
                ):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key=_write_error_key(path, "image_settings_closed"),
                    )
                _LOGGER.debug("%s: setting %s", self._device_name, _describe(updates))
                try:
                    result = await self._async_send(
                        method,
                        *args,
                        on_result=partial(
                            self._async_cancelled_write_done, path, updates, context
                        ),
                        on_error=partial(
                            self._async_cancelled_write_failed, path, context
                        ),
                    )
                except UpdateFailed as err:
                    # Found by the worker: said as above, for the value written.
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key=_write_error_key(
                            path, err.translation_key or "image_settings_closed"
                        ),
                    ) from err
        except ISAPIError as err:
            self._async_store_changed_before(path, err, context)
            raise await self._async_write_error(path, err) from err
        if error := self._apply_write_result(path, updates, context, result):
            raise error
        if not self._stopping:
            # Not while unloading: the poll would only be refused.
            await self.async_request_refresh()

    @callback
    def _async_store_changed_before(
        self, path: str, err: ISAPIError, context: Context | None
    ) -> None:
        """Show, and tell the user about, what a failed write changed first.

        The camera may have switched other settings off to make room, before the
        request that failed: it is in that state, whether the write worked or not.
        """
        if not err.also_changed:
            return
        others = self._as_settings_spell(err.also_changed)
        self._async_log_also_changed(path, others, context)
        self._async_store_known(others)

    @callback
    def _async_store_known(self, values: dict[str, str]) -> None:
        """Store the values a write is known to have set, and show them.

        Not async_set_updated_data: the other values are not read again, and after
        a failed poll they are stale. It would count as a successful refresh, make
        the entities available again, and reschedule the polling. The refresh that
        follows a write does that, once it works.
        """
        self.data = {**self.data, **values}
        self.async_update_listeners()

    async def _async_cancelled_write_failed(
        self, path: str, context: Context | None, err: BaseException
    ) -> None:
        """Deal with the error of a write whose action was cancelled while it ran."""
        if isinstance(err, ISAPIError):
            self._async_store_changed_before(path, err, context)
        await self._async_cancelled_request_failed(err)

    async def _async_cancelled_write_done(
        self,
        path: str,
        updates: dict[str, str],
        context: Context | None,
        result: ImageWriteResult,
    ) -> None:
        """Show what a write did when the action that asked for it was cancelled.

        The device made the change anyway, and with polling disabled nothing else
        would ever show it. The lock is still held here, so the refresh that
        follows a write is only started, to run once it is released.
        """
        if (
            not self._apply_write_result(path, updates, context, result)
            and not self._stopping
        ):
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), f"{self.name} refresh"
            )

    def _apply_write_result(
        self,
        path: str,
        updates: dict[str, str],
        context: Context | None,
        result: ImageWriteResult,
    ) -> HomeAssistantError | None:
        """Store what a write changed, and return the error to raise if refused."""
        _LOGGER.debug(
            "%s: %s %s (status %s, %s)%s",
            self._device_name,
            "set" if result.success else "not set",
            _describe(updates),
            result.status_code,
            result.sub_status,
            f", also changed {result.also_changed}" if result.also_changed else "",
        )
        # The camera may have had to switch other settings off first, even when it
        # then refused the change itself: show them as they are on the camera, and
        # tell the user.
        others = self._as_settings_spell(result.also_changed)
        self._async_log_also_changed(path, others, context)
        if result.success and result.sub_status == REBOOT_REQUIRED:
            # Applied, but only in effect once the camera restarts.
            self._async_tell(
                path,
                "was changed, and takes effect once the camera restarts",
                context,
            )
        if not result.success:
            if others:
                self._async_store_known(others)
            # The English description from the library is not part of the message,
            # only the code of the device is.
            placeholders = {"code": result.sub_status}
            if not others and (
                # A linked write also sets the enabled flag of its mode.
                conflict := _conflict_key(result.sub_status, updates)
            ):
                # If the camera switched the blocker off first, and still refused,
                # the blocker is no longer the reason.
                key = conflict
            elif (
                result.status_code == 403
                and result.sub_status in PRIVILEGE_SUB_STATUSES
            ):
                key = "image_setting_not_allowed"
            else:
                key = "image_setting_refused"
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=_write_error_key(path, key),
                translation_placeholders=placeholders,
            )
        self._async_store_known({**others, **updates})
        return None

    def _async_log_also_changed(
        self, path: str, others: dict[str, str], context: Context | None
    ) -> None:
        """Tell the user about each setting changed to make room for another."""
        requested = self._async_entity_name(path)[0]
        for other_path, value in others.items():
            action = "turned off" if value.lower() in _OFF_VALUES else f"set to {value}"
            self._async_tell(
                other_path,
                f"was {action} automatically so that {requested} could be changed",
                context,
                # The entry is about this action when the setting has no entity.
                fallback=path,
            )

    @callback
    def _async_tell(
        self,
        path: str,
        message: str,
        context: Context | None,
        fallback: str | None = None,
    ) -> None:
        """Log what happened to a setting, and put it in the logbook.

        The logbook entry belongs to the action that asked for the change, and to
        the device; it links to the entity of the setting, or else to the entity
        of the fallback setting, so that the views of either show it.
        """
        name, entity_id = self._async_entity_name(path)
        if entity_id is None and fallback is not None:
            entity_id = self._async_entity_name(fallback)[1]
        _LOGGER.info("%s %s", name, message)
        data: dict[str, str] = {ATTR_NAME: name, ATTR_MESSAGE: message}
        if (device_id := self._async_device_id()) is not None:
            data[ATTR_DEVICE_ID] = device_id
        if entity_id is not None:
            data[ATTR_ENTITY_ID] = entity_id
        self.hass.bus.async_fire(EVENT_IMAGE_SETTING_CHANGED, data, context=context)

    def _async_device(self) -> dr.DeviceEntry | None:
        """Return the camera's device in the device registry."""
        identifier = self.config_entry.runtime_data.device_id
        if self.channel is not None:
            # A camera attached to an NVR is the device of its channel.
            identifier = f"{identifier}_{self.channel}"
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        return registry.async_get_device_by_identifier((DOMAIN, identifier), entry_id)

    def _async_device_id(self) -> str | None:
        """Return the ID of the camera's device in the device registry."""
        device = self._async_device()
        return device.id if device else None

    def _async_entity_name(self, path: str) -> tuple[str, str | None]:
        """Return the name and entity ID of the entity for a setting, if any.

        A mode that comes with an enabled flag, such as BLC, has one entity, for the
        mode: the camera reports the flag when it turns the feature off. Without an
        entity of this setup, disabled or not offered, a known setting gets the name
        its entity would have, and only another one its path.
        """
        # Looked up in lower case; a path no setting has is shown as it is.
        key = path.lower()
        for setting in self.settings:
            if (flag := setting.linked_enabled_path) and flag.lower() == key:
                path = setting.path
                key = path.lower()
                break
        if (entity_id := self.entity_ids.get(key)) is None or (
            state := self.hass.states.get(entity_id)
        ) is None:
            return self._async_setting_name(key, path), None
        return state.name, entity_id

    @callback
    def _async_setting_name(self, key: str, path: str) -> str:
        """Return the name the entity of a setting would have, else its path.

        The key is the path in lower case.
        """
        if (known := _KNOWN_SETTINGS.get(key)) is not None:
            platform, key = known
            translations = async_get_cached_translations(
                self.hass, self.hass.config.language, "entity", DOMAIN
            )
            if name := translations.get(
                f"component.{DOMAIN}.entity.{platform}.{key}.name"
            ):
                return f"{self._async_device_name()} {name}"
        return self._spellings.get(key, path)

    @callback
    def _async_device_name(self) -> str:
        """Return the name of the camera's device, as its entities are named.

        The device of its channel for a camera attached to an NVR.
        """
        device = self._async_device()
        if device is not None and (name := device.name_by_user or device.name):
            return name
        return self.config_entry.runtime_data.device_name

    async def _async_write_error(
        self, path: str, err: ISAPIError
    ) -> HomeAssistantError:
        """Return the translated error for a write the device did not take."""
        if isinstance(err, ISAPIAuthError) and err.status_code == 401:
            await async_complete(self._async_reject_credentials())
            key = "invalid_auth"
        elif isinstance(err, ISAPIAuthError):
            key = "image_setting_not_allowed"
        elif isinstance(err, ISAPIConnectionError):
            key = "cannot_connect"
        else:
            key = "image_setting_error"
        return HomeAssistantError(
            translation_domain=DOMAIN, translation_key=_write_error_key(path, key)
        )


# The keys of the stored values of the device's own controls: "true" or "false".
def output_path(output_id: str) -> str:
    """Return the key of an alarm output: whether it is active."""
    return f"output:{output_id}"


def input_path(input_id: str) -> str:
    """Return the key of an alarm input: whether it raises alarms."""
    return f"input:{input_id}"


def input_state_path(input_id: str) -> str:
    """Return the key of an alarm input's signal: whether it is active now."""
    return f"input_state:{input_id}"


def holiday_path(holiday_id: str) -> str:
    """Return the key of a holiday: whether it is enabled."""
    return f"holiday:{holiday_id}"


# The lists of a device's controls, as the retry of the setup reads them again.
OUTPUT_LIST = "outputs"
INPUT_LIST = "inputs"
HOLIDAY_LIST = "holidays"


@dataclass(frozen=True)
class DevicePort:
    """An alarm input or output of the device, or of a camera behind an NVR."""

    id: str
    # A port of a camera behind an NVR, read through the NVR's I/O proxy.
    proxy: bool
    # The NVR channel of the camera the port is on; None for the device's own.
    channel: int | None
    # The port's number on its camera, or on the device.
    number: str


def _device_port(port_id: str, proxy: bool) -> DevicePort:
    """Return a port; a camera's on an NVR has an ID of channel x 100 + port."""
    if proxy and port_id.isdigit() and int(port_id) >= 100:
        channel, number = divmod(int(port_id), 100)
        return DevicePort(port_id, True, channel, str(number))
    return DevicePort(port_id, proxy, None, port_id)


class HikvisionDeviceCoordinator(HikvisionImageCoordinator):
    """Poll the alarm inputs and outputs, and the holidays, of the device.

    The NVR's own and those of the cameras on its digital channels, or a standalone
    camera's. It shares the client of the image settings, and writes and deals with
    a rejected password as their coordinators do.
    """

    _update_failed_key = "device_controls_update_failed"
    _closed_key = "settings_closed"

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HikvisionConfigEntry,
        client: HikvisionImageClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, [])
        self.name = f"{DOMAIN} device controls"
        self.update_interval = DEVICE_SCAN_INTERVAL
        # None of the detections: they belong to the cameras.
        self.detections = []
        # What the device has, found by the first poll.
        self.outputs: list[DevicePort] | None = None
        self.inputs: list[DevicePort] | None = None
        # The inputs whose signal can be read: a device may allow their flag only.
        self.input_states: list[DevicePort] | None = None
        self.holidays: dict[str, Holiday] = {}
        # The lists the first poll could not get now, the device busy or out of
        # reach, by name and whether through the NVR's proxy: read again later by
        # the retry of the setup, which sets the entry up again once they come.
        self.unreached_lists: list[tuple[str, bool]] = []
        # The NVR's cameras' ports too.
        self._proxy = config_entry.runtime_data.is_nvr
        # Whether the device gives every state in one request, local and proxied:
        # None until asked.
        self._status_list: dict[bool, bool | None] = {False: None, True: None}
        # Of the poll that runs: whether the device answered any read, and the last
        # read that could not be done now.
        self._answered = False
        self._unread: ISAPIError | None = None
        # Of the poll that runs: whether a read did not reach the device. The next
        # ones are not sent: each would wait for its timeout, holding the client.
        # But the lists of controls while discovering: what the device answers is
        # kept, and only what it did not is read again by the retry of the setup.
        self._unreachable = False
        self._discovering = False
        # The paths of the port states read one by one with an answer: one the
        # device refuses when first asked is not asked again, also if the status
        # list went missing after the first poll.
        self._states_read: set[str] = set()
        # The same for the inputs' enabled flags: a setup out of reach may not
        # have asked for them.
        self._enabled_read: set[str] = set()

    @property
    def found(self) -> bool:
        """Return whether the device has any of these."""
        return bool(self.outputs or self.inputs or self.input_states or self.holidays)

    @override
    async def _async_read(self) -> dict[str, str]:
        """Read the controls the device has. The caller holds the lock.

        The first poll keeps only what the device answers: a port it does not
        support, or does not allow, gets no entity. One that cannot be read now has
        no value: its entity is unavailable until it can. A rejected password stops
        the poll.

        Each poll reads the input lists, which give whether each raises alarms, the
        state of every port in one request where the device can, and the holidays.
        A poll after the first in which the device answered none of them fails, so
        that it is reported, and the entities are unavailable until it answers.
        """
        discovering = self.outputs is None or self.inputs is None
        self._discovering = discovering
        self._answered = False
        self._unread = None
        self._unreachable = False
        sides = (False, True) if self._proxy else (False,)
        values: dict[str, str] = {}
        unreached: list[tuple[str, bool]] = []
        if discovering:
            outputs: list[DevicePort] = []
            for proxy in sides:
                ports, absent = await self._async_try(
                    partial(self.client.get_output_ports, proxy=proxy), listing=True
                )
                if ports is None and not absent:
                    unreached.append((OUTPUT_LIST, proxy))
                outputs.extend(_device_port(port.id, proxy) for port in ports or ())
        inputs: list[DevicePort] = []
        # Every input listed: whether it is active is read whatever its flag.
        listed_inputs: list[DevicePort] = []
        for proxy in sides:
            if not discovering and not any(
                port.proxy == proxy for port in self.inputs or ()
            ):
                # None was kept: refused, or none the device has.
                continue
            ports, absent = await self._async_try(
                partial(self.client.get_input_ports, proxy=proxy), listing=True
            )
            if ports is None and not absent:
                unreached.append((INPUT_LIST, proxy))
            for port in ports or ():
                device_port = _device_port(port.id, proxy)
                if not discovering and device_port not in (self.inputs or ()):
                    # Left out by the first poll, which the device refused its flag:
                    # not asked again.
                    continue
                inputs.append(device_port)
                if discovering:
                    listed_inputs.append(device_port)
                if port.enabled is None:
                    enabled, absent = await self._async_try(
                        partial(self.client.get_input_enabled, port.id)
                    )
                    if absent and (
                        discovering or input_path(port.id) not in self._enabled_read
                    ):
                        inputs.remove(device_port)
                        if self.inputs is not None and not discovering:
                            # Not asked again; its state, read apart, stays.
                            self.inputs = [
                                kept for kept in self.inputs if kept != device_port
                            ]
                        continue
                else:
                    enabled = port.enabled
                if enabled is not None:
                    self._enabled_read.add(input_path(port.id))
                    values[input_path(port.id)] = "true" if enabled else "false"
        if discovering:
            self.outputs = outputs
            self.inputs = inputs
            # Also those whose flag the device refuses: their state may be readable.
            self.input_states = listed_inputs
        values |= await self._async_read_states(sides)
        holidays: list[Holiday] | None = None
        # Not once none was kept: refused, or none the device has.
        if discovering or self.holidays:
            holidays, absent = await self._async_try(
                self.client.get_holidays, listing=True
            )
            if holidays is None and not absent:
                unreached.append((HOLIDAY_LIST, False))
        if discovering:
            self.unreached_lists = unreached
        if holidays is not None:
            listed = {holiday.id: holiday for holiday in holidays}
            if discovering:
                self.holidays = listed
            else:
                self.holidays |= {
                    holiday_id: holiday
                    for holiday_id, holiday in listed.items()
                    if holiday_id in self.holidays
                }
            for holiday_id in self.holidays:
                if (holiday := listed.get(holiday_id)) is not None:
                    values[holiday_path(holiday_id)] = (
                        "true" if holiday.enabled else "false"
                    )
        if not discovering and not self._answered and self._unread is not None:
            # Out of reach, or busy: the first poll records what it could not get,
            # for the retry of the setup, instead.
            raise self._unread
        return values

    async def _async_read_states(self, sides: tuple[bool, ...]) -> dict[str, str]:
        """Read whether each port is active: in one request where the device can."""
        assert self.outputs is not None and self.input_states is not None
        values: dict[str, str] = {}
        for proxy in sides:
            if self._status_list[proxy] is False or not any(
                port.proxy == proxy for port in (*self.outputs, *self.input_states)
            ):
                # One by one, or none to read: an unused list that times out would
                # stop the other reads of the poll.
                continue
            states, absent = await self._async_try(
                partial(self.client.get_io_status, proxy=proxy)
            )
            if absent:
                # Asked port by port from now on.
                self._status_list[proxy] = False
                continue
            if states is None:
                continue
            self._status_list[proxy] = True
            for state in states:
                if state.type == "output":
                    values[output_path(state.id)] = "true" if state.active else "false"
                elif state.type == "input":
                    values[input_state_path(state.id)] = (
                        "true" if state.active else "false"
                    )
        for ports, read, path in (
            (self.outputs, self.client.get_output_active, output_path),
            (self.input_states, self.client.get_input_active, input_state_path),
        ):
            for port in list(ports):
                # Only where the device has no status list: one that could not
                # answer for now would lose the ports it refuses one by one.
                if (
                    self._status_list[port.proxy] is not False
                    or path(port.id) in values
                ):
                    continue
                active, absent = await self._async_try(partial(read, port.id))
                if absent and path(port.id) not in self._states_read:
                    # A state the device refuses when first asked has no entity,
                    # and is not asked again. An input keeps its switch.
                    ports.remove(port)
                elif active is not None:
                    values[path(port.id)] = "true" if active else "false"
                if absent or active is not None:
                    self._states_read.add(path(port.id))
        return values

    async def _async_try[_T](
        self, job: Callable[[], _T], *, listing: bool = False
    ) -> tuple[_T | None, bool]:
        """Send a read; return its result, or None if it could not be done now.

        And whether the device lacks it: it does not support it, or does not allow
        it. A rejected password stops the poll. Once a read did not reach the
        device, the next ones of the poll are not sent, and could not be done now.
        While discovering, the lists of controls still are: each one got is kept,
        and the retry of the setup reads again only the others.
        """
        if self.closed or self._stopping:
            # Unloading: the reload or the removal waits for this poll, which holds
            # the client.
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key=self._closed_key
            )
        if self._unreachable and not (listing and self._discovering):
            return None, False
        try:
            result = await self._async_send(job)
        except ISAPINotSupportedError as err:
            if err.status_code == 503:
                # Busy: it may answer later, as for the errors below.
                _LOGGER.debug("%s: unable to read: %s", self._device_name, err)
                self._unread = err
                return None, False
            self._answered = True
            return None, True
        except ISAPIAuthError as err:
            if err.status_code == 401:
                raise
            _LOGGER.debug("%s: not allowed: %s", self._device_name, err)
            self._answered = True
            return None, True
        except ISAPIError as err:
            _LOGGER.debug("%s: unable to read: %s", self._device_name, err)
            self._unread = err
            self._unreachable |= isinstance(err, ISAPIConnectionError)
            return None, False
        self._answered = True
        return result, False

    async def async_set_output(
        self, output_id: str, active: bool, context: Context | None = None
    ) -> None:
        """Make an alarm output active or inactive."""
        path = output_path(output_id)
        await self._async_write(
            self.client.set_output_active,
            (output_id, active),
            path,
            {path: "true" if active else "false"},
            context,
        )

    async def async_set_input(
        self, input_id: str, enabled: bool, context: Context | None = None
    ) -> None:
        """Enable or disable an alarm input."""
        path = input_path(input_id)
        await self._async_write(
            self.client.set_input_enabled,
            (input_id, enabled),
            path,
            {path: "true" if enabled else "false"},
            context,
        )

    async def async_set_holiday(
        self, holiday_id: str, enabled: bool, context: Context | None = None
    ) -> None:
        """Enable or disable a holiday."""
        path = holiday_path(holiday_id)
        await self._async_write(
            self.client.set_holiday_enabled,
            (holiday_id, enabled),
            path,
            {path: "true" if enabled else "false"},
            context,
        )
