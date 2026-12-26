"""The Hikvision integration."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
import logging
import math
from typing import Any
import uuid
from xml.etree.ElementTree import ParseError

from pyhik.constants import SENSOR_MAP
from pyhik.hikvision import HikCamera, VideoChannel, get_video_channels
from pyhik.image import ImageChannelInfo
from pyhik.isapi import (
    ISAPIAuthError,
    ISAPIClient,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
)
import requests

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_CONFIRMED_ID,
    CONNECTION_KEYS,
    DOMAIN,
    ISSUE_ENTRY_ID,
    SOURCE_USERS_TIMEOUT,
)
from .coordinator import (
    HikvisionImageClient,
    HikvisionImageCoordinator,
    async_close_client,
    async_mark_login_rejected,
    async_stop_later,
    async_stop_stream,
    run_marking_rejection,
)
from .identity import (
    async_check_identity_owner,
    async_enable_with_former_devices,
    async_learn_derived_id,
    async_link_to_kept_devices,
    async_record_own_id,
    async_record_random_id,
    async_restore_device_disabled,
    async_settle_identities,
    async_track_former_devices,
    confirmed_id,
    is_made_up_id,
    needs_device_confirmation,
    origin_unknown,
    unconfirmed_id_issue_id,
)
from .tasks import async_complete, async_run_to_end

_LOGGER = logging.getLogger(__name__)

# The entries whose failed setup could not unload its platforms: only a restart
# sets them up again, as the platforms are still set up.
_PLATFORMS_LEFT: HassKey[set[str]] = HassKey(f"{DOMAIN}_platforms_left")

# The data of the failed setups of each entry whose event stream could not be
# stopped: the next setup stops them first.
_STREAMS_LEFT: HassKey[dict[str, list[HikvisionData]]] = HassKey(
    f"{DOMAIN}_streams_left"
)


# How long to wait before trying the image settings again after a failed read,
# twice as long after each failed reload in a row, up to the limit: each reload
# restarts the event stream and the video.
IMAGE_SETTINGS_RETRY_INTERVAL = timedelta(minutes=5)
IMAGE_SETTINGS_RETRY_MAX = timedelta(hours=6)
# The failed reads in a row, by entry, across its setups.
_IMAGE_RETRIES: HassKey[dict[str, int]] = HassKey(f"{DOMAIN}_image_retries")
# Enough to reach the limit.
_IMAGE_RETRY_DOUBLINGS = math.ceil(
    math.log2(IMAGE_SETTINGS_RETRY_MAX / IMAGE_SETTINGS_RETRY_INTERVAL)
)

# What the event stream feeds, in the order they are set up: before the image
# settings are read, as a camera that is slow to answer must not hold back the
# events of its stream. The cameras last: their setup waits for the WebRTC provider.
EVENT_PLATFORMS = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.CAMERA]
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


@dataclass
class HikvisionData:
    """Data class for Hikvision runtime data."""

    camera: HikCamera
    # What the entities and the device are registered under: stable, unlike the ID
    # pyHik makes up for a device whose own ID is too short.
    device_id: str
    # What pyHik puts in front of the events of the stream: the ID it gives now.
    stream_id: str
    device_name: str
    device_type: str
    # An NVR: its attached cameras are read through it, each on a device of its
    # own.
    is_nvr: bool
    host: str
    username: str
    password: str
    channels: dict[int, VideoChannel] = field(default_factory=dict)
    # A standalone camera has one, an NVR one per attached camera: they share the
    # client and the login.
    image_coordinators: list[HikvisionImageCoordinator] = field(default_factory=list)
    # The stop of the event stream, shared by everything that stops it
    stream_stop: asyncio.Task[None] | None = None
    # Whether a reload is scheduled to read the image settings again
    image_retry_scheduled: bool = False
    # The settings of the entry this setup connected with
    connection: dict[str, object] = field(default_factory=dict)
    # Set once the device rejected the credentials of this setup: nothing more is
    # sent with them, as repeated failed logins can lock the account.
    login_rejected: bool = False
    # Set by the worker whose request got a 401, before the loop records it: a
    # snapshot queued behind that request must not send the password meanwhile.
    rejected_in_a_worker: bool = False
    # When an unload stops waiting for what got the stream source of the cameras:
    # one wait for all of them, as Home Assistant removes them one after the other.
    source_users_deadline: float | None = None
    # Set once settings saved after a failed unload retired this setup's: only a
    # restart applies them.
    connection_retired: bool = False
    # Set once a flow saved settings and asked for a reload: an unload of that
    # reload that fails asks for a restart, also with the same settings.
    reload_wanted: bool = False


type HikvisionConfigEntry = ConfigEntry[HikvisionData]


@callback
def _async_confirm_made_up_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Stop the setup until the user confirms the device is the entry's."""
    issue_id = unconfirmed_id_issue_id(entry.entry_id)
    if not needs_device_confirmation(entry, camera_id):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        # What the confirmation records: a derived ID is checked again.
        data={
            ISSUE_ENTRY_ID: entry.entry_id,
            CONF_CONFIRMED_ID: confirmed_id(camera_id),
        },
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=(
            "unconfirmed_id" if origin_unknown(entry) else "changed_derived_id"
        ),
        translation_placeholders={"name": entry.title},
    )
    raise ConfigEntryError(
        translation_domain=DOMAIN,
        translation_key="unconfirmed_id",
        translation_placeholders={"name": entry.title},
    )


async def async_setup_entry(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Set up Hikvision from a config entry."""
    _check_no_platforms_left(hass, entry)
    await _async_stop_earlier_streams(hass, entry)
    # Before the first await: a flow can save new settings while this setup still
    # connects with these, which are the ones it must be compared with.
    connection = _connection_settings(entry)
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    ssl = entry.data[CONF_SSL]
    # Entries created before the option existed only verified when using SSL
    verify_ssl = entry.data.get(CONF_VERIFY_SSL, ssl)

    protocol = "https" if ssl else "http"
    url = f"{protocol}://{host}"

    camera, camera_id = await _async_connect(
        hass, entry, connection, url, port, username, password, verify_ssl
    )
    stream_id = str(camera_id)
    device_id = stream_id
    # Only where the ID came from: learned once the device is the entry's.
    async_record_random_id(hass, entry, camera_id, learn_derived=False)
    _async_confirm_made_up_id(hass, entry, camera_id)
    made_up = isinstance(camera_id, uuid.UUID) and is_made_up_id(entry)
    if made_up:
        # Kept for a camera that makes one up: a real or derived ID is not lent.
        device_id = str(entry.unique_id)
    async_check_identity_owner(hass, entry, device_id, stream_id)
    # Not before the ownership check: another entry's device would keep its ID here.
    async_learn_derived_id(hass, entry, camera_id)
    async_record_own_id(hass, entry, camera_id)
    given_ids = async_settle_identities(hass, entry, device_id, stream_id, made_up)

    device_name = camera.get_name or host
    device_type = camera.get_type or "Camera"
    is_nvr = device_type == "NVR"

    # For NVRs, fetch video channel information
    channels: dict[int, VideoChannel] = {}
    if is_nvr:
        channel_list = await _async_send_while_wanted(
            hass,
            entry,
            connection,
            get_video_channels,
            host,
            port,
            username,
            password,
            ssl,
            verify_ssl,
        )
        channels = {ch.id: ch for ch in channel_list}
        _LOGGER.debug("Found %d video channels", len(channels))

    entry.runtime_data = HikvisionData(
        camera=camera,
        device_id=device_id,
        stream_id=stream_id,
        device_name=device_name,
        device_type=device_type,
        is_nvr=is_nvr,
        host=host,
        username=username,
        password=password,
        channels=channels,
        connection=connection,
    )

    _LOGGER.debug(
        "Device %s (type=%s) initial event_states: %s",
        device_name,
        device_type,
        camera.current_event_states,
    )

    # For NVRs or devices with no detected events, try to fetch events from ISAPI
    # Use broader notification methods for NVRs since they often use 'record' etc.
    if is_nvr or not camera.current_event_states:
        nvr_notification_methods = {"center", "HTTP", "record", "email", "beep"}

        def fetch_and_inject_nvr_events() -> None:
            """Fetch and inject NVR events in a single executor job."""
            try:
                nvr_events = camera.get_event_triggers(nvr_notification_methods)
            except (requests.exceptions.RequestException, ParseError) as err:
                _LOGGER.warning("Unable to fetch event triggers from %s: %s", host, err)
                return

            _LOGGER.debug("NVR events fetched with extended methods: %s", nvr_events)
            if nvr_events:
                # Map raw event type names to friendly names using SENSOR_MAP
                mapped_events: dict[str, list[int]] = {}
                for event_type, channels in nvr_events.items():
                    event_key = event_type.lower()
                    # Skip videoloss - used as watchdog by pyhik, not a real sensor
                    if event_key == "videoloss":
                        continue
                    friendly_name = SENSOR_MAP.get(event_key)
                    if friendly_name is None:
                        _LOGGER.debug("Skipping unmapped event type: %s", event_type)
                        continue
                    if friendly_name in mapped_events:
                        mapped_events[friendly_name].extend(channels)
                    else:
                        mapped_events[friendly_name] = list(channels)
                _LOGGER.debug("Mapped NVR events: %s", mapped_events)
                if mapped_events:
                    camera.inject_events(mapped_events)
            else:
                _LOGGER.debug(
                    "No event triggers returned from %s. "
                    "Ensure events are configured on the device",
                    host,
                )

        await _async_send_while_wanted(
            hass, entry, connection, fetch_and_inject_nvr_events
        )

    await _async_start_stream(hass, entry, host)

    # This setup's: an unload waiting for the same stop can end first, and remove it
    # from the entry.
    data = entry.runtime_data

    async def _async_stop_stream(event: Event) -> None:
        # No unload at shutdown: the image settings client is closed here too.
        try:
            await _async_stop_stream_or_at_shutdown(hass, entry, data)
        finally:
            await _async_close_image_settings(data)

    # pyHik's stream thread is non-daemonic and publishes straight into hass, so
    # it has to be joined before the event loop closes. Starting it yields, so
    # the stop event may already have been fired by the time we get here, and
    # listening for it now would never hear it.
    if hass.is_stopping:
        # Tried again at once if it fails: no stop listener would try it later.
        await _async_stop_stream_or_at_shutdown(hass, entry, entry.runtime_data)
        raise ConfigEntryNotReady("Home Assistant is stopping")

    # The entry can be unloaded after the stop, when a one-time listener is gone.
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_stop_stream)
    )

    # Events first: the stream is running, and their entities must exist.
    event_platforms = [p for p in EVENT_PLATFORMS if p in PLATFORMS]
    image_platforms = [p for p in PLATFORMS if p not in EVENT_PLATFORMS]
    # The platforms whose setup started, for the clean-up.
    forwarded: list[Platform] = []
    # Also if the setup fails before the platforms moved them.
    entry.async_on_unload(lambda: async_restore_device_disabled(hass, entry))

    try:
        # Again, with no await until the device is registered: another entry for
        # the device may have been set up while the stream started.
        async_check_identity_owner(hass, entry, device_id, stream_id)
        # Register the main device before platforms that use via_device
        device_registry = dr.async_get(hass)
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            name=device_name,
            manufacturer="Hikvision",
            model=device_type,
        )
        if made_up:
            async_link_to_kept_devices(
                hass, entry, device_id, given_ids, before_platforms=True
            )

        # Checked before each: the cameras would preload with old credentials.
        await _async_forward(
            hass,
            entry,
            event_platforms,
            forwarded,
            lambda: _check_still_wanted(hass, entry, connection),
        )

        _check_still_wanted(hass, entry, connection)
        entry.runtime_data.image_coordinators = await _async_setup_image_settings(
            hass,
            entry,
            host,
            port,
            username,
            password,
            ssl,
            verify_ssl,
            is_nvr,
        )
        if hass.is_stopping:
            # The stop listener ran before this client existed.
            await _async_close_image_settings(entry.runtime_data)
            entry.runtime_data.image_coordinators = []
        # Fails the setup, whose clean-up unloads the platforms set up so far.
        _check_still_wanted(hass, entry, connection)

        await _async_forward(
            hass,
            entry,
            image_platforms,
            forwarded,
            lambda: _check_connection_kept(entry, connection),
        )
        # Refused while the platforms were set up, as a diagnostics read can be.
        _check_not_refused(hass, entry, connection)
        if made_up:
            # Again, for the channel devices the platforms registered.
            async_link_to_kept_devices(hass, entry, device_id, given_ids)
        async_restore_device_disabled(hass, entry)
        async_enable_with_former_devices(hass, entry)
        entry.async_on_unload(async_track_former_devices(hass, entry))
        if not entry.runtime_data.image_retry_scheduled:
            # Read, or not to be tried again: the next failure waits the least.
            hass.data.get(_IMAGE_RETRIES, {}).pop(entry.entry_id, None)
    except BaseException as err:
        # Unless the unload says it worked: one that raises leaves them too.
        platforms_left = True

        async def _async_clean_up() -> None:
            # A setup that fails, or is cancelled, does not call async_unload_entry:
            # what it started is stopped here, each step even if one before failed.
            nonlocal platforms_left
            # One wait for what got the sources, shared by the cameras, as at an
            # unload.
            entry.runtime_data.source_users_deadline = (
                hass.loop.time() + SOURCE_USERS_TIMEOUT
            )
            try:
                # First: the stream would keep logging in, maybe with rejected
                # credentials, while the cameras wait for their stream's users.
                await _async_stop_stream_or_at_shutdown(hass, entry, entry.runtime_data)
            finally:
                try:
                    platforms_left = not (
                        await hass.config_entries.async_unload_platforms(
                            entry, forwarded
                        )
                    )
                finally:
                    # Once the polling stops and a request under way ends.
                    await _async_close_image_settings(entry.runtime_data)

        try:
            # To its end, even if the setup is cancelled again meanwhile.
            await async_complete(_async_clean_up())
        except Exception:
            # Why the setup failed is what matters (a retry, or reauth): an error
            # while cleaning up does not replace it.
            _LOGGER.exception("Error while cleaning up after a failed setup")
        finally:
            # Also when cancelled again: the clean-up has ended then too.
            _async_record_platforms_left(hass, entry, platforms_left)
        if platforms_left and not isinstance(err, asyncio.CancelledError):
            # Not tried again: the next setup would find them still set up.
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="unload_failed"
            ) from err
        if isinstance(err, ConfigEntryAuthFailed):
            # The credentials may have been replaced, or Home Assistant began to
            # stop, while it cleaned up.
            raise _auth_failed_error(hass, entry, connection) from err
        raise


async def _async_forward(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    platforms: list[Platform],
    forwarded: list[Platform],
    check: Callable[[], None],
) -> None:
    """Set up the platforms one at a time, each to its end, recording each one.

    Together, one that fails would end the wait while the others still add their
    entities, after the clean-up.
    """
    for platform in platforms:
        check()
        forwarded.append(platform)
        await async_complete(
            hass.config_entries.async_forward_entry_setups(entry, [platform])
        )


async def _async_connect(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    connection: dict[str, object],
    url: str,
    port: int,
    username: str,
    password: str,
    verify_ssl: bool,
) -> tuple[HikCamera, object]:
    """Connect to the device, and return it with the ID it gives."""

    async def _async_connected_late(late: HikCamera) -> None:
        """Ask for credentials the device rejected once the setup was cancelled.

        A cancelled setup raises no error that would ask for them.
        """
        if (
            late.get_id is None
            and late.auth_failed
            and _reauth_wanted(hass, entry, connection)
        ):
            entry.async_start_reauth(hass)

    def _connect() -> HikCamera:
        # Checked when the job runs: a busy executor can start it after new
        # settings were saved, or once Home Assistant began to stop.
        if hass.is_stopping or _connection_settings(entry) != connection:
            raise _SettingsReplacedError
        return HikCamera(url, port, username, password, verify_ssl)

    host = entry.data[CONF_HOST]
    try:
        camera = await async_run_to_end(hass, _connect, on_result=_async_connected_late)
    except _SettingsReplacedError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="connection_replaced"
        ) from err
    except requests.exceptions.RequestException as err:
        raise ConfigEntryNotReady(f"Unable to connect to {host}") from err

    if (camera_id := camera.get_id) is None:
        if camera.auth_failed:
            raise _auth_failed_error(hass, entry, connection)
        raise ConfigEntryNotReady(f"Unable to get device ID from {host}")
    # Nothing more is sent with settings replaced meanwhile.
    _check_still_wanted(hass, entry, connection)
    return camera, camera_id


async def _async_stop_earlier_streams(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Stop the event streams that failed setups of the entry could not stop.

    Before a new connection: their threads still log in with their credentials,
    the device would get two streams, and only the last setup's data is kept.
    """
    left = hass.data.get(_STREAMS_LEFT, {}).get(entry.entry_id, [])
    while left:
        data = left[0]
        try:
            await async_stop_stream(hass, data)
        except Exception as err:
            raise ConfigEntryNotReady(
                f"Unable to stop the event stream of an earlier setup of {entry.title}"
            ) from err
        _drop_stream_left(left, data)


def _drop_stream_left(left: list[HikvisionData], data: HikvisionData) -> None:
    """Forget a stream left once it is stopped, unless a retry did meanwhile."""
    left[:] = [other for other in left if other is not data]


async def _async_stop_stream_or_at_shutdown(
    hass: HomeAssistant, entry: HikvisionConfigEntry, data: HikvisionData
) -> None:
    """Stop the event stream, or try again when Home Assistant stops.

    Its thread would keep the process from ending. A failed setup loses the entry's
    own stop listener, and a retry replaces its data: the next setup tries again
    too, before it connects (see _async_stop_earlier_streams).
    """
    try:
        await async_stop_stream(hass, data)
    except Exception:
        if hass.is_stopping:
            # Its stop event may have been fired already, and a listener would not
            # hear it: tried again right away instead.
            await async_stop_stream(hass, data)
            return
        left = hass.data.setdefault(_STREAMS_LEFT, {}).setdefault(entry.entry_id, [])
        left.append(data)

        async def _async_stop_left() -> None:
            await async_stop_stream(hass, data)
            _drop_stream_left(left, data)

        # Also until then: a setup whose credentials were rejected is not retried.
        # It tries once more as Home Assistant stops, unless a try worked before.
        async_stop_later(hass, f"the event stream of {entry.title}", _async_stop_left)
        raise


def _check_not_refused(
    hass: HomeAssistant, entry: HikvisionConfigEntry, connection: dict[str, object]
) -> None:
    """Stop a setup whose password the device refused meanwhile.

    The stream and the polling stopped with the refusal: loaded, nothing would run.
    """
    data = entry.runtime_data
    if data.login_rejected or data.rejected_in_a_worker:
        raise _auth_failed_error(hass, entry, connection)


def _check_connection_kept(
    entry: HikvisionConfigEntry, connection: dict[str, object]
) -> None:
    """Stop a setup whose settings were replaced: the reload applies the new ones."""
    if _connection_settings(entry) != connection:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="connection_replaced"
        )


def _check_still_wanted(
    hass: HomeAssistant, entry: HikvisionConfigEntry, connection: dict[str, object]
) -> None:
    """Stop a setup that Home Assistant stopping, or new settings, made pointless.

    The reload that applies new settings waits for this setup to end: it would
    connect with the old ones meanwhile.
    """
    if hass.is_stopping or _connection_settings(entry) != connection:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="connection_replaced"
        )


async def _async_start_stream(
    hass: HomeAssistant, entry: HikvisionConfigEntry, host: str
) -> None:
    """Start the event stream, to its end even if the setup is cancelled meanwhile.

    A setup that is cancelled, or fails, while it starts stops it again: its
    thread keeps the process from ending.
    """
    data = entry.runtime_data

    def _start_stream() -> None:
        # Checked when the job runs: a busy executor can start it after new
        # settings were saved, or once Home Assistant began to stop.
        if hass.is_stopping or _connection_settings(entry) != data.connection:
            raise _SettingsReplacedError
        data.camera.start_stream()

    try:
        await async_run_to_end(hass, _start_stream)
    except BaseException as err:
        try:
            await async_complete(_async_stop_stream_or_at_shutdown(hass, entry, data))
        except Exception:
            # Why the setup failed is what matters.
            _LOGGER.exception("Error stopping the event stream of %s", host)
        if isinstance(err, _SettingsReplacedError):
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="connection_replaced"
            ) from err
        raise


async def _async_send_while_wanted[_T](
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    connection: dict[str, object],
    job: Callable[..., _T],
    *args: Any,
) -> _T:
    """Run a request of the setup in the executor, unless it is no longer wanted.

    Checked when the job runs: a busy executor can start it after new settings were
    saved, or once Home Assistant began to stop.
    """

    def _send() -> _T:
        if hass.is_stopping or _connection_settings(entry) != connection:
            raise _SettingsReplacedError
        return job(*args)

    try:
        # To its end even if the setup is cancelled: the reload that follows must
        # not connect while it still runs with the old settings.
        return await async_run_to_end(hass, _send)
    except _SettingsReplacedError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="connection_replaced"
        ) from err


async def _async_setup_image_settings(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    host: str,
    port: int,
    username: str,
    password: str,
    ssl: bool,
    verify_ssl: bool,
    is_nvr: bool,
) -> list[HikvisionImageCoordinator]:
    """Discover the image settings of a camera, or of the cameras of an NVR.

    Image settings are an optional extra: a device that does not offer them, or
    does not allow reading them, simply gets no image entities.
    """

    async def _async_close_unused(unused: ISAPIClient) -> None:
        """Close a client made for a setup that was cancelled meanwhile.

        Once more if the close was cancelled before it ran, as Home Assistant
        cancels the queued executor jobs when it stops: nothing else knows the
        client, to close it.
        """

        async def _async_close_it() -> None:
            await async_run_to_end(hass, unused.close)

        try:
            await async_close_client(hass, unused.close)
        except Exception:
            _LOGGER.exception("Error closing the image settings client of %s", host)
            # Nothing else knows it: tried again until it closes.
            async_stop_later(
                hass, f"the image settings client of {host}", _async_close_it
            )

    client = await async_run_to_end(
        hass,
        ISAPIClient,
        host,
        port,
        username,
        password,
        ssl,
        verify_ssl,
        on_result=_async_close_unused,
    )
    # Shared with the coordinators: the client is closed once, whichever closes it.
    # Under its lock: the cameras of an NVR found so far can be reached meanwhile,
    # by the diagnostics for one, and it is not closed under a running request.
    shared = HikvisionImageClient(hass, host, client)

    async def _async_close() -> None:
        """Close the client; a failure is logged, and the close tried again."""
        try:
            await shared.async_close()
        except Exception:
            # Why the client is closed (no image settings, a rejected password, a
            # failed setup) matters more than the close: it is not replaced.
            _LOGGER.exception("Error closing the image settings client of %s", host)

    discovery = _ImageDiscovery(hass, entry, host, shared, _async_close)
    try:
        if is_nvr:
            coordinators = await discovery.async_nvr_cameras()
        else:
            coordinators = await discovery.async_camera()
    except BaseException:
        # Anything unexpected, or a cancelled setup, must not leave it open. Not
        # closed twice: a path that already closed it is not repeated.
        await _async_close()
        raise
    if not coordinators:
        await _async_close()
    return coordinators


class _SettingsReplacedError(Exception):
    """New settings were saved for the entry before a request was sent."""


class _ImageDiscovery:
    """Read the image settings of a device with a new client.

    The cameras of an NVR are read through its proxy endpoints, with the channel
    IDs it lists, and share the client.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HikvisionConfigEntry,
        host: str,
        shared: HikvisionImageClient,
        close: Callable[[], Awaitable[None]],
    ) -> None:
        """Initialize the discovery."""
        self._hass = hass
        self._entry = entry
        self._host = host
        self._shared = shared
        self._close = close

    async def _async_send[_T](self, job: Callable[[], _T]) -> _T:
        """Send a discovery request, one at a time on the client.

        The cameras of an NVR found so far can be reached meanwhile, by the
        diagnostics for one, while the next ones are read. So a request waits for
        theirs, to its end even if the setup is cancelled (the client is closed
        after it), and is not sent once one of them got the credentials rejected
        or the client was closed, as it is when Home Assistant stops.

        A 401 is recorded before the lock is released, also one that comes back
        once the setup was cancelled: what waits for the lock must not send the
        rejected password again. New credentials are then asked for all the same.

        Not sent either once new settings were saved for the entry, while it waited
        for the lock or for a worker: the setup ends, and the reload applies them.
        """
        shared = self._shared
        rejected = False

        def _rejected() -> None:
            nonlocal rejected
            rejected = True
            shared.credentials_rejected = True
            async_mark_login_rejected(self._hass, self._entry)

        async def _async_request_failed(err: BaseException) -> None:
            if isinstance(err, ISAPIAuthError) and err.status_code == 401:
                _rejected()

        entry = self._entry
        connection = entry.runtime_data.connection

        def _send() -> _T:
            # Checked again when the job runs: a busy executor can start it after
            # new settings were saved, or once Home Assistant began to stop.
            if self._hass.is_stopping or _connection_settings(entry) != connection:
                raise _SettingsReplacedError
            return run_marking_rejection(entry.runtime_data, job)

        try:
            async with shared.lock:
                if shared.credentials_rejected:
                    # Sending them again could lock the account.
                    raise ISAPIAuthError("The device rejected the credentials", 401)
                if shared.closed:
                    raise ConfigEntryNotReady("The image settings client is closed")
                try:
                    return await async_run_to_end(
                        self._hass, _send, on_error=_async_request_failed
                    )
                except ISAPIAuthError as err:
                    if err.status_code == 401:
                        _rejected()
                    raise
                except _SettingsReplacedError as err:
                    # Only the reload that follows applies them: this setup ends,
                    # without asking for credentials the entry already has.
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN,
                        translation_key="connection_replaced",
                    ) from err
        except asyncio.CancelledError:
            if rejected:
                # Once the lock is released: closing the client takes it.
                await self._async_rejected()
            raise

    async def _async_rejected(self) -> HomeAssistantError:
        """Stop what uses the rejected password, ask for new credentials.

        Return the error to raise. The device rejects the credentials, not just this
        request. The event stream would keep using them, so it is stopped before new
        ones are asked for: to its end even if the setup is cancelled meanwhile, and
        asked for here, as a cancelled setup raises no error that would ask for them.
        """
        hass = self._hass
        entry = self._entry
        async_mark_login_rejected(hass, entry)

        async def _async_recover() -> None:
            try:
                # First: the event stream would keep using them while the client
                # closes.
                await async_stop_stream(hass, entry.runtime_data)
            except Exception:
                # Still ask for new credentials: the clean-up of the failed setup
                # tries to stop the stream again.
                _LOGGER.exception("Error stopping the event stream of %s", self._host)
            await self._close()
            if _reauth_wanted(hass, entry, entry.runtime_data.connection):
                entry.async_start_reauth(hass)

        await async_complete(_async_recover())
        return _auth_failed_error(hass, entry, entry.runtime_data.connection)

    async def _async_first_refresh(
        self, coordinator: HikvisionImageCoordinator, what: str
    ) -> bool:
        """Read the first values; return whether they could be read."""
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady as err:
            if coordinator.credentials_rejected:
                # Rejected, after new settings were saved or Home Assistant began
                # to stop: the setup ends, and stops the stream with them.
                raise _auth_failed_error(
                    self._hass, self._entry, self._entry.runtime_data.connection
                ) from err
            # The events work without the image settings, so do not hold them back.
            _LOGGER.warning("Unable to read the image values of %s: %s", what, err)
            if _may_work_later(err):
                _async_retry_image_settings_later(self._hass, self._entry)
            return False
        return True

    async def async_camera(self) -> list[HikvisionImageCoordinator]:
        """Discover the image settings of a standalone camera."""
        host = self._host
        try:
            # To its end even if the setup is cancelled: the client is closed after
            # it.
            settings = await self._async_send(self._shared.client.get_image_settings)
        except ISAPIAuthError as err:
            if err.status_code == 401:
                raise await self._async_rejected() from err
            _LOGGER.warning(
                "Not allowed to read the image settings of %s: %s", host, err
            )
            return []
        except ISAPIConnectionError as err:
            _LOGGER.warning("Unable to read the image settings of %s: %s", host, err)
            _async_retry_image_settings_later(self._hass, self._entry)
            return []
        except ISAPIError as err:
            if isinstance(err, ISAPINotSupportedError):
                _LOGGER.debug("%s does not support image settings", host)
            else:
                _LOGGER.warning(
                    "Unable to read the image settings of %s: %s", host, err
                )
                if _may_work_later(err):
                    _async_retry_image_settings_later(self._hass, self._entry)
            return []
        except HomeAssistantError:
            # What stops the setup.
            raise
        except Exception:
            # Optional: the video and events go on without the image settings.
            _LOGGER.exception("Unexpected error reading the image settings of %s", host)
            return []
        coordinator = HikvisionImageCoordinator(
            self._hass, self._entry, self._shared, settings
        )
        if not await self._async_first_refresh(coordinator, host):
            return []
        return [coordinator]

    async def _async_list_image_channels(self) -> list[ImageChannelInfo]:
        """Return the enabled cameras an NVR lists, or none if it cannot list them."""
        host = self._host
        try:
            image_channels = await self._async_send(
                partial(self._shared.client.get_image_channels, proxy=True)
            )
        except ISAPIError as err:
            if isinstance(err, ISAPIAuthError) and err.status_code == 401:
                raise await self._async_rejected() from err
            if _may_work_later(err):
                # Whether it is logged or not: the device may only have been busy.
                _async_retry_image_settings_later(self._hass, self._entry)
            if isinstance(err, ISAPINotSupportedError):
                _LOGGER.debug("%s does not list image channels: %s", host, err)
            elif isinstance(err, ISAPIAuthError):
                _LOGGER.warning(
                    "Not allowed to read the image settings of %s: %s", host, err
                )
            else:
                _LOGGER.warning(
                    "Unable to read the image settings of %s: %s", host, err
                )
            return []
        except HomeAssistantError:
            # What stops the setup.
            raise
        except Exception:
            # Optional: the video and events go on without the image settings.
            _LOGGER.exception("Unexpected error listing the image channels of %s", host)
            return []
        return [
            image_channel
            for image_channel in image_channels
            if image_channel.enabled is not False
        ]

    async def async_nvr_cameras(self) -> list[HikvisionImageCoordinator]:
        """Discover the image settings of the cameras attached to an NVR."""
        host = self._host
        client = self._shared.client
        coordinators: list[HikvisionImageCoordinator] = []
        for image_channel in await self._async_list_image_channels():
            channel = image_channel.id
            what = f"channel {channel} of {host}"
            try:
                settings = await self._async_send(
                    partial(client.get_image_settings, channel, proxy=True)
                )
            except ISAPINotSupportedError:
                # The NVR may list a camera that it cannot proxy.
                _LOGGER.debug("%s has no image settings", what)
                continue
            except ISAPIError as err:
                if isinstance(err, ISAPIAuthError) and err.status_code == 401:
                    raise await self._async_rejected() from err
                _LOGGER.warning(
                    "Unable to read the image settings of %s: %s", what, err
                )
                if _may_work_later(err):
                    _async_retry_image_settings_later(self._hass, self._entry)
                continue
            except HomeAssistantError:
                # What stops the setup.
                raise
            except Exception:
                # The others, the video and the events go on without it.
                _LOGGER.exception(
                    "Unexpected error reading the image settings of %s", what
                )
                continue
            coordinator = HikvisionImageCoordinator(
                self._hass, self._entry, self._shared, settings, channel
            )
            # Before its first refresh: a 401 there stops the others too.
            self._entry.runtime_data.image_coordinators = [*coordinators, coordinator]
            if await self._async_first_refresh(coordinator, what):
                coordinators.append(coordinator)
        self._entry.runtime_data.image_coordinators = coordinators
        return coordinators


async def _async_close_image_settings(data: HikvisionData) -> None:
    """Stop the polling of every camera, then close the client they share.

    The client is closed once no request is using it.
    """
    coordinators = data.image_coordinators
    for coordinator in coordinators[1:]:
        await coordinator.async_shutdown()
    if coordinators:
        await coordinators[0].async_close()


def _may_work_later(err: BaseException) -> bool:
    """Return whether a failed read may work if it is tried again later.

    Only a camera that could not be reached, or answered that it cannot serve the
    request now (an HTTP 5xx is how a busy camera answers), may answer later. One
    that does not allow the read, or does not have it, will not change its mind,
    and neither will an answer that could not be read: trying again would only
    reload the entry, and restart its event stream, every few minutes.

    The first refresh wraps the error of the camera, so the causes are followed.
    """
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, ISAPIConnectionError):
            return True
        if isinstance(cause, ISAPIError):
            return (
                not isinstance(cause, (ISAPIAuthError, ISAPINotSupportedError))
                and cause.status_code is not None
                and cause.status_code >= 500
            )
        cause = cause.__cause__
    return False


def _async_retry_image_settings_later(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Try the image settings again later, by reloading the entry.

    The camera may only have been busy or restarting, and without this its image
    entities would be missing until the integration is reloaded by hand. The
    timer goes with the entry: an unload, or a failed setup, cancels it. One per
    setup, whatever failed: each camera of an NVR that fails asks for it, and one
    reload reads them all again.
    """
    data = entry.runtime_data
    if data.image_retry_scheduled:
        return
    data.image_retry_scheduled = True
    retries = hass.data.setdefault(_IMAGE_RETRIES, {})
    failed = retries.get(entry.entry_id, 0)
    retries[entry.entry_id] = failed + 1
    # The doubling stops once past the limit: the delay would overflow.
    delay = min(
        IMAGE_SETTINGS_RETRY_INTERVAL * 2 ** min(failed, _IMAGE_RETRY_DOUBLINGS),
        IMAGE_SETTINGS_RETRY_MAX,
    )

    @callback
    def _reload(_now: datetime) -> None:
        # Nor once the password was rejected: a reload would send it again, and
        # cancel the reauthentication that waits for a new one.
        if (
            hass.is_stopping
            or data.login_rejected
            # Recorded by the worker the refusal came back to, before the event
            # loop marks it.
            or data.rejected_in_a_worker
            or any(
                coordinator.credentials_rejected
                for coordinator in data.image_coordinators
            )
        ):
            return
        if entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
            # Still set up, as an NVR reads its cameras one after the other: later.
            _arm()
            return
        # Nor once its unload has begun: the timer only goes once it is done, and the
        # reload would set the entry up again.
        if entry.state is ConfigEntryState.LOADED:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    def _arm() -> None:
        entry.async_on_unload(async_call_later(hass, delay, _reload))

    _arm()


async def async_unload_entry(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Unload a config entry.

    Run to its end even if cancelled, and reported as it ended: Home Assistant
    leaves an unload that raises CancelledError unfinished until a restart.
    """
    task = asyncio.current_task()
    # The cancellations requested before the unload are not its to withdraw.
    cancelling = task.cancelling() if task is not None else 0
    coordinators = list(entry.runtime_data.image_coordinators)
    for coordinator in coordinators:
        # Before the first await: a request ending meanwhile must not start a
        # reauthentication. Not a shutdown: the unload can fail.
        coordinator.unloading = True

    async def _async_unload_failed() -> None:
        """Deal with what the unload deferred, the entry staying loaded."""
        # A camera removed later waits for what got its source again.
        entry.runtime_data.source_users_deadline = None
        if (
            not await async_retire_replaced_connection(hass, entry)
            and entry.runtime_data.reload_wanted
        ):
            # The flow that asked for the reload said it worked.
            async_ask_for_a_restart(hass, entry)
        for coordinator in coordinators:
            coordinator.unloading = False
        # Once: they share the login, and the first stops the others.
        for coordinator in coordinators[:1]:
            # Without hiding why the unload failed.
            try:
                await coordinator.async_unload_failed()
            except Exception:
                _LOGGER.exception(
                    "Error while resuming %s after a failed unload", entry.title
                )
        # Settings saved while it resumed.
        await async_retire_replaced_connection(hass, entry)

    unload_error: BaseException | None = None
    entry.runtime_data.source_users_deadline = hass.loop.time() + SOURCE_USERS_TIMEOUT

    async def _async_unload() -> None:
        nonlocal unload_error
        try:
            if _connection_settings(entry) != entry.runtime_data.connection:
                # First once new settings were saved: the stream would keep logging
                # in with the old ones while the cameras unload.
                try:
                    await async_stop_stream(hass, entry.runtime_data)
                except Exception:
                    # Tried again once the platforms are gone.
                    _LOGGER.exception(
                        "Error stopping the event stream of %s", entry.title
                    )
            await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
            # Each step even if the one before failed.
            try:
                # Unless a rejection stopped it already.
                await _async_stop_stream_or_at_shutdown(hass, entry, entry.runtime_data)
            finally:
                # Once the polling stops and a request under way ends.
                try:
                    await _async_close_image_settings(entry.runtime_data)
                except Exception:
                    # The platforms are gone, and the client tries its close again
                    # by itself: the entry is unloaded, and can be set up again.
                    _LOGGER.exception(
                        "Error closing the image settings client of %s", entry.title
                    )
        except BaseException as err:
            # The entry stays loaded until a restart.
            unload_error = err
            await _async_unload_failed()
            raise

    try:
        await async_complete(_async_unload())
    except asyncio.CancelledError:
        # Withdrawn: Home Assistant would leave the entry unloading.
        if task is not None:
            while task.cancelling() > cancelling:
                task.uncancel()
        if unload_error is None:
            # The platforms are gone, the stream stopped and the client closed.
            return
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="unload_failed"
        ) from unload_error


def _reauth_wanted(
    hass: HomeAssistant, entry: HikvisionConfigEntry, connection: dict[str, object]
) -> bool:
    """Return whether a setup whose credentials were rejected should ask for new ones.

    Not while Home Assistant stops, nor for credentials already replaced: the
    reload applying them has aborted the reauthentication flows already.
    """
    return not hass.is_stopping and _connection_settings(entry) == connection


def _auth_failed_error(
    hass: HomeAssistant, entry: HikvisionConfigEntry, connection: dict[str, object]
) -> HomeAssistantError:
    """Return the error a setup raises when the device rejects its credentials.

    ConfigEntryAuthFailed makes Home Assistant start a reauthentication, so only
    when one is wanted: otherwise the setup is only not ready.
    """
    if _reauth_wanted(hass, entry, connection):
        return ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        )
    return ConfigEntryNotReady(
        translation_domain=DOMAIN, translation_key="connection_replaced"
    )


def _connection_settings(entry: HikvisionConfigEntry) -> dict[str, object]:
    """Return the settings of the entry that a setup connects with."""
    return {key: entry.data.get(key) for key in CONNECTION_KEYS}


async def async_retire_replaced_connection(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> bool:
    """Stop what still connects with settings the entry no longer has.

    After a failed unload, new settings only apply after a restart: the old ones
    must not be sent meanwhile, as repeated failed logins can lock the account.
    Return whether the settings were replaced.
    """
    data = entry.runtime_data
    if _connection_settings(entry) == data.connection:
        return False
    async_ask_for_a_restart(hass, entry)
    data.connection_retired = True
    async_mark_login_rejected(hass, entry)
    if hass.is_stopping:
        # Its stop stops them.
        return True

    async def _async_retire() -> None:
        try:
            await async_stop_stream(hass, data)
        finally:
            try:
                await _async_close_image_settings(data)
            finally:
                # The image entities stay until the restart, and their writes are
                # refused: they are shown unavailable. Once the client is closed, so
                # that no request still running can mark them available again.
                _async_set_image_settings_retired(data)

    try:
        await async_complete(_async_retire())
    except Exception:
        _LOGGER.exception("Error stopping the old connection of %s", entry.title)
        async_stop_later(hass, f"the old connection of {entry.title}", _async_retire)
    return True


@callback
def _async_set_image_settings_retired(data: HikvisionData) -> None:
    """Show the image entities of a connection that was retired as unavailable."""
    for coordinator in data.image_coordinators:
        coordinator.async_show_error(
            UpdateFailed(
                translation_domain=DOMAIN, translation_key="image_settings_retired"
            )
        )


@callback
def async_mark_replaced_connection(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Stop the cameras sending settings the entry no longer has.

    Before the reload that applies the new ones, which stops the rest: the image
    settings send nothing once their settings are replaced. Recorded too: if the
    unload of that reload fails, only a restart applies them.
    """
    entry.runtime_data.reload_wanted = True
    if _connection_settings(entry) != entry.runtime_data.connection:
        async_mark_login_rejected(hass, entry)


def _check_no_platforms_left(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Stop a setup of an entry whose failed setup could not unload its platforms.

    Their entities still use that setup's data: only a restart sets it up again.
    """
    if entry.entry_id in hass.data.get(_PLATFORMS_LEFT, set()):
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="unload_failed"
        )


@callback
def _async_record_platforms_left(
    hass: HomeAssistant, entry: HikvisionConfigEntry, left: bool
) -> None:
    """Record that a failed setup could not unload its platforms, if it could not.

    A reauthentication the setup started then saves its credentials for the
    restart, instead of reloading the entry.
    """
    if left:
        hass.data.setdefault(_PLATFORMS_LEFT, set()).add(entry.entry_id)


@callback
def async_needs_a_restart(hass: HomeAssistant, entry: HikvisionConfigEntry) -> bool:
    """Return whether only a restart sets the entry up again.

    Home Assistant does not set up an entry whose unload failed, and a setup would
    find the platforms a failed one could not unload.
    """
    return entry.state is ConfigEntryState.FAILED_UNLOAD or (
        entry.entry_id in hass.data.get(_PLATFORMS_LEFT, set())
    )


@callback
def async_ask_for_a_restart(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Tell the user to restart: the saved settings wait for an unload that failed.

    The flow that saved them already said it worked.
    """
    # Not persistent: the restart it asks for clears it.
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"restart_required_{entry.entry_id}",
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="restart_required",
        translation_placeholders={"name": entry.title},
    )
