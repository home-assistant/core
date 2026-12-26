"""The Hikvision integration."""

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Any, NamedTuple, cast
import uuid
from xml.etree.ElementTree import ParseError

from pyhik.constants import NVR_DEVICE, SENSOR_MAP
from pyhik.hikvision import HikCamera, VideoChannel, get_video_channels
from pyhik.image import ImageChannelInfo, ImageSetting
from pyhik.isapi import (
    DETECTIONS,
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
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_CAMERA_ENDPOINTS,
    CONF_CONFIRMED_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    CONF_STABLE_ID,
    CONNECTION_KEYS,
    DOMAIN,
    ISSUE_ENTRY_ID,
    SIGNAL_DEVICE_CONTROLS,
    SOURCE_USERS_TIMEOUT,
)
from .coordinator import (
    INPUT_LIST,
    OUTPUT_LIST,
    ClientCloser,
    ConnectionReplacedError,
    HikvisionDeviceCoordinator,
    HikvisionImageClient,
    HikvisionImageCoordinator,
    async_close_client,
    async_end_reauth_wait,
    async_mark_login_rejected,
    async_start_reauth,
    async_stop_later,
    async_stop_stream,
    connection_replaced,
    entry_removed,
    log_credentials_rejected,
    run_marking_rejection,
    stream_stop_holds,
)
from .identity import (
    async_channels_to_place_as_the_recorder,
    async_check_identity_owner,
    async_enable_with_former_devices,
    async_keep_a_made_up_id,
    async_keep_channels_as_on_the_recorder,
    async_keep_disabled_on_the_recorder,
    async_learn_derived_id,
    async_link_to_kept_devices,
    async_record_own_id,
    async_record_random_id,
    async_restore_device_disabled,
    async_settle_identities,
    async_track_former_devices,
    confirmed_id,
    is_made_up_id,
    is_random_id_made_up,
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


# How long to wait before trying the image settings again after a failed read
IMAGE_SETTINGS_RETRY_INTERVAL = timedelta(minutes=5)
# How long the setup reads the cameras of an NVR, before leaving the rest for later.
NVR_DISCOVERY_TIME = timedelta(minutes=1)
# The entries whose next setup is the retry's reload: one the user started, or a
# restart, checks again the cameras found without the settings for good.
_RETRY_RELOADS: HassKey[set[str]] = HassKey(f"{DOMAIN}_retry_reloads")
# The cameras of each NVR that took long to read, or failed: read after the others
# by the next setup, which would otherwise spend its time on them again.
_SLOW_CHANNELS: HassKey[dict[str, set[int]]] = HassKey(f"{DOMAIN}_slow_channels")
SLOW_CHANNEL_TIME = timedelta(seconds=10)
# When each camera of an NVR was last tried, failed or not, by entry: the one
# tried longest ago goes first among equals, so that each gets its turn.
_CHANNEL_TURNS: HassKey[dict[str, dict[int, int]]] = HassKey(f"{DOMAIN}_channel_turns")


class _CameraRead(NamedTuple):
    """What a setup read of a camera of an NVR, kept as its polls change it."""

    settings: list[ImageSetting]
    values: Any
    detections: list[str] | None
    unreached: list[str]
    # Whether its last poll worked: one that failed shows it unavailable still.
    success: bool
    # Whether its image settings were asked for: a camera the NVR did not list
    # then was read for its detections only.
    image_asked: bool


# What a setup read of each camera of an NVR, by entry, with the settings it read
# them with: a setup that runs out of time keeps those it does not get to.
_CAMERAS_READ: HassKey[
    dict[
        str,
        tuple[
            tuple[dict[str, object], str],
            dict[int, _CameraRead],
            # The cameras found to have nothing to read: none left to read.
            set[int],
        ],
    ]
] = HassKey(f"{DOMAIN}_cameras_read")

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
    # An NVR, or a recorder that reports the type of a camera: its attached
    # cameras are read through it, each on a device of its own.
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
    # Whether pyHik made up the ID the device gives, a random one
    random_stream_id: bool = False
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
    # The refusals of the credentials heard, numbered, and the last one heard when
    # a flow checked the entry's settings with the device and saved them, also
    # unchanged: a refusal heard before that and still being dealt with asks for
    # none. One heard after it does.
    refusals: int = 0
    refusals_checked: int = 0
    # The refusal of the stream heard while the entry unloaded, without image
    # settings to resume that: a failed unload asks for new ones. 0 for none.
    stream_rejection_deferred: int = 0
    # Set once an unload of this setup has failed: Home Assistant only marks the
    # entry so a moment later, and a refusal dealt with in between asks at once.
    unload_failed: bool = False


type HikvisionConfigEntry = ConfigEntry[HikvisionData]


@callback
def _async_confirm_made_up_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Stop the setup until the user confirms the device is the entry's.

    See needs_device_confirmation. A device that gives another derived ID than the
    stable ID recorded for an entry with a made-up ID would take them too.
    """
    issue_id = unconfirmed_id_issue_id(entry.entry_id)
    if needs_device_confirmation(entry, camera_id):
        translation_key = (
            "unconfirmed_id" if origin_unknown(entry) else "changed_device"
        )
    elif (
        isinstance(camera_id, uuid.UUID)
        and not is_random_id_made_up(camera_id)
        and (stable_id := entry.data.get(CONF_STABLE_ID)) is not None
        and str(camera_id) != stable_id
    ):
        translation_key = "changed_device"
    else:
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
        translation_key=translation_key,
        translation_placeholders={"name": entry.title},
    )
    raise ConfigEntryError(
        translation_domain=DOMAIN,
        translation_key="unconfirmed_id",
        translation_placeholders={"name": entry.title},
    )


@callback
def _async_record_stable_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Record the first stable ID a device gives for an entry with a made-up ID.

    pyHik 0.5.1 derives it from the serial number or MAC address, or it is the
    device's own: a reconfiguration or a reauthentication checks the device against
    it, as the setup takes the device that answers. A random one, from a device
    with neither, tells nothing.
    """
    if (
        CONF_STABLE_ID in entry.data
        or is_random_id_made_up(camera_id)
        or not is_made_up_id(entry)
    ):
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_STABLE_ID: str(camera_id)}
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
    async_keep_a_made_up_id(hass, entry, camera_id)
    # Only where the ID came from: learned once the device is the entry's.
    async_record_random_id(hass, entry, camera_id, learn_derived=False)
    _async_confirm_made_up_id(hass, entry, camera_id)
    made_up = isinstance(camera_id, uuid.UUID) and is_made_up_id(entry)
    if made_up:
        # Kept for a camera that makes one up: a real or derived ID is not lent.
        device_id = str(entry.unique_id)
    async_check_identity_owner(hass, entry, device_id, stream_id)
    # Not before the ownership check: another entry's device would keep its ID here.
    _async_record_stable_id(hass, entry, camera_id)
    async_learn_derived_id(hass, entry, camera_id)
    async_record_own_id(hass, entry, camera_id)
    given_ids = async_settle_identities(hass, entry, device_id, stream_id, made_up)

    device_name = camera.get_name or host
    device_type = camera.get_type or "Camera"
    _async_forget_another_recorder(
        hass, entry, stream_id, is_random_id_made_up(camera_id)
    )
    is_nvr = device_type == "NVR" or entry.data.get(CONF_RECORDER, False)
    if is_nvr:
        # Also a recorder that reports a camera type: pyHik only asks for the video
        # of each of its cameras by channel once it knows the device is a recorder.
        camera.device_type = NVR_DEVICE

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
        random_stream_id=is_random_id_made_up(camera_id),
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
    # Those of a recorder set up as an NVR whose devices its platforms register.
    recorder_channels: dict[str, set[str]] = {}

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
        if entry.data.get(CONF_RECORDER):
            # Set up as a camera before, it has the entities of its cameras on
            # its own device, which the platforms move. Before the links, which
            # move those of a channel that has a device already.
            async_keep_disabled_on_the_recorder(hass, entry, device_id)
            recorder_channels = async_channels_to_place_as_the_recorder(
                hass, entry, device_id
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
        # The binary sensors were set up before the discovery, with the events:
        # those of the device's controls are added now.
        async_dispatcher_send(hass, SIGNAL_DEVICE_CONTROLS.format(entry.entry_id))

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
        async_keep_channels_as_on_the_recorder(
            hass, entry, device_id, recorder_channels
        )
        async_restore_device_disabled(hass, entry)
        async_enable_with_former_devices(hass, entry)
        entry.async_on_unload(async_track_former_devices(hass, entry))

        entry.async_on_unload(_async_watch_stream_credentials(hass, entry))
    except BaseException as err:
        # The devices the platforms registered stay: the next setup no longer
        # counts them as the recorder's.
        async_keep_channels_as_on_the_recorder(
            hass, entry, device_id, recorder_channels
        )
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
            async_start_reauth(hass, entry, connection)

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
            raise _connection_refused_error(hass, entry, connection)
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


async def _async_login_rejected(
    hass: HomeAssistant, entry: HikvisionConfigEntry, refusal: int | None = None
) -> None:
    """Stop everything that would send a password the device refuses, and ask again.

    The stream and the image settings use the same login. The refusal is numbered
    as it was heard, if it was not (see HikvisionData.refusals).
    """
    data = entry.runtime_data
    if refusal is None:
        refusal = data.refusals = data.refusals + 1
    async_mark_login_rejected(hass, entry)
    if coordinators := data.image_coordinators:
        # Stops the stream too, and asks for new credentials.
        await coordinators[0].async_stream_rejected(
            after_failed_unload=data.unload_failed, refusal=refusal
        )
        return
    try:
        await async_stop_stream(hass, data)
    except Exception:
        # New credentials are asked for all the same: nothing else would. Nor would
        # anything stop it, which still sends the rejected ones.
        _LOGGER.exception(
            "Error while stopping the event stream of %s", data.device_name
        )
        async_stop_later(
            hass,
            f"the event stream of {entry.title}",
            partial(async_stop_stream, hass, data),
        )
    # Not once the entry is going away, or set up again with a stream of its own.
    if hass.is_stopping or getattr(entry, "runtime_data", None) is not data:
        return
    if entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS and not data.unload_failed:
        # If the unload fails, the entry stays loaded with its stream stopped: new
        # credentials are asked for then.
        data.stream_rejection_deferred = refusal
        return
    # Still loaded after an unload that failed, unless new settings were saved for
    # it, or the same ones checked with the device meanwhile.
    if (
        entry.state
        not in (
            ConfigEntryState.LOADED,
            ConfigEntryState.UNLOAD_IN_PROGRESS,
            ConfigEntryState.FAILED_UNLOAD,
        )
        or not _reauth_wanted(hass, entry, data.connection)
        or refusal <= data.refusals_checked
    ):
        return
    log_credentials_rejected(entry)
    async_start_reauth(hass, entry)


# What the watch of the credentials is registered for, after the ID of the stream:
# no event has this name. pyHik calls every callback when its stream changes state.
STREAM_CREDENTIALS = "stream_credentials"


@callback
def _async_watch_stream_credentials(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> Callable[[], None]:
    """Ask for new credentials when the event stream is refused them.

    The stream is the only thing that talks to every device all the time, so it is
    the first to notice a changed password, also on a device with no image
    settings, or with all of them disabled. pyHik slows the stream down when it
    happens, so that the account is not locked by retries, but does not give up: the
    stream is stopped here, and so are the image settings, which use the same login.
    Reauthentication reloads the entry, with a new stream. Returns what stops the
    watch.
    """
    data = entry.runtime_data
    camera = data.camera
    handled = False

    @callback
    def _async_check() -> None:
        nonlocal handled
        # Not once the stream is being stopped: on purpose, or by a request that
        # found the password rejected, which deals with it. A stop that failed, as
        # the one of an unload that failed for it can, left the stream running.
        if handled or data.login_rejected or not camera.stream_auth_failed:
            return
        # Queued before an unload that ended: the entry no longer has this setup.
        if getattr(entry, "runtime_data", None) is not data:
            return
        refusal = data.refusals = data.refusals + 1
        if stream_stop_holds(data):
            if (
                entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
                and not data.unload_failed
            ):
                # The stop of an unload: if it fails, the entry stays loaded, and
                # new credentials are asked for then.
                data.stream_rejection_deferred = refusal
            return
        handled = True
        # At once: a snapshot, or a request waiting for a worker, must not send
        # the password again meanwhile. The cameras stop their video.
        async_mark_login_rejected(hass, entry)
        entry.async_create_background_task(
            hass,
            async_complete(_async_login_rejected(hass, entry, refusal)),
            f"{DOMAIN} stream credentials",
        )

    def _changed(_sensor: str) -> None:
        # From the thread of the stream.
        with contextlib.suppress(RuntimeError):
            hass.loop.call_soon_threadsafe(_async_check)

    watch = f"{data.stream_id}.{STREAM_CREDENTIALS}"
    camera.add_update_callback(_changed, watch)
    # It may have been refused before this was registered.
    _async_check()
    return lambda: camera.remove_update_callback(_changed, watch)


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

    # Also at the unload, or a failed setup's clean-up: a close that failed here is
    # tried again then.
    entry.async_on_unload(_async_close)
    discovery = _ImageDiscovery(hass, entry, host, shared, _async_close)
    try:
        if is_nvr:
            coordinators = await discovery.async_nvr_cameras()
        else:
            coordinators = await discovery.async_camera()
        if (device := await discovery.async_device_controls(coordinators)) is not None:
            coordinators = [*coordinators, device]
    except BaseException:
        # Anything unexpected, or a cancelled setup, must not leave it open. Not
        # closed twice: a path that already closed it is not repeated.
        await _async_close()
        raise
    if discovery.retries:
        _async_retry_image_settings_later(
            hass,
            entry,
            discovery.retries,
            (host, port, username, password, ssl, verify_ssl),
        )
    if not coordinators:
        await _async_close()
    return coordinators


class _SettingsReplacedError(Exception):
    """New settings were saved for the entry before a request was sent."""


@callback
def _async_had_camera_settings(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> bool:
    """Return whether the camera endpoints of the device worked before.

    It is a camera: an error from them now is not one of a recorder that reports
    the type of a camera.
    """
    read = entry.data.get(CONF_CAMERA_ENDPOINTS)
    data = entry.runtime_data
    # Read under a made-up ID: tells nothing of a device that gives its own.
    return (read is True and data.random_stream_id) or read == data.stream_id


@callback
def _async_record_camera_endpoints(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Record that the camera endpoints of the device answered, with its ID.

    Not once new connection settings were saved: the device may be another.
    """
    if connection_replaced(entry):
        return
    data = entry.runtime_data
    read = True if data.random_stream_id else data.stream_id
    if entry.data.get(CONF_CAMERA_ENDPOINTS) != read:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_CAMERA_ENDPOINTS: read}
        )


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
        # Whether a device set up as a recorder may be a camera that was busy.
        self._maybe_a_busy_camera = False
        # What failed and may work later, to read again.
        self.retries: list[_Probe] = []
        # Found to be a recorder: set up again as one, nothing more is read.
        self._recorder = False
        # The cameras the NVR lists that have no image settings, for good.
        self._image_absent: set[int] = set()
        # The cameras read, and found with no detection at all.
        self._detections_absent: set[int | None] = set()
        # Whether the NVR listed its cameras: one it did not list has none then.
        self._listed = False

    def _retry(self, probe: _Probe) -> None:
        """Read this again later."""
        if probe not in self.retries:
            self.retries.append(probe)

    def _retry_unreached_detections(
        self, coordinator: HikvisionImageCoordinator
    ) -> None:
        """Read again later the detections the first poll could not reach."""
        if coordinator.unreached_detections:
            self._retry(
                read_detections(
                    coordinator.unreached_detections, coordinator.detection_channel
                )
            )

    async def _async_send[_T](self, job: Callable[[], _T]) -> _T:
        """Send a discovery request, one at a time on the client.

        A 401 is recorded before the lock is released, even after a cancelled
        setup: what waits for the lock must not send the rejected password again.
        """
        shared = self._shared
        camera = self._entry.runtime_data.camera
        rejected = False

        async def _async_request_failed(err: BaseException) -> None:
            nonlocal rejected
            # Recorded by the client; asked for once the lock is released.
            rejected = isinstance(err, ISAPIAuthError) and err.status_code == 401

        try:
            async with shared.lock:
                # The stream runs before the discovery, and may have been refused the
                # password already: its watch only starts once the setup ends.
                if shared.credentials_rejected or camera.stream_auth_failed:
                    # Sending them again could lock the account.
                    raise ISAPIAuthError("The device rejected the credentials", 401)
                if shared.closed:
                    raise ConfigEntryNotReady("The image settings client is closed")
                try:
                    return await shared.async_send(
                        self._hass, self._entry, job, on_error=_async_request_failed
                    )
                except ConnectionReplacedError as err:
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
                async_start_reauth(hass, entry)

        await async_complete(_async_recover())
        return _auth_failed_error(hass, entry, entry.runtime_data.connection)

    async def _async_first_refresh(
        self,
        coordinator: HikvisionImageCoordinator,
        what: str,
        probe: _Probe,
        failed_for_good: set[int] | None = None,
    ) -> bool:
        """Read the first values; return whether they could be read.

        A camera whose values cannot be read later either is added to
        failed_for_good, if given.
        """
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
            if coordinator.settings and _refused(err):
                # Found, but not allowed to be read now: kept, unavailable, as the
                # polls read them once the user's access is given back.
                self._retry_unreached_detections(coordinator)
                return True
            if _may_work_later(err):
                self._retry(probe)
            elif failed_for_good is not None and coordinator.channel is not None:
                failed_for_good.add(coordinator.channel)
            return False
        self._retry_unreached_detections(coordinator)
        return True

    async def _async_detections_only(
        self,
        found: list[HikvisionImageCoordinator],
        channel: int | None,
        what: str,
    ) -> HikvisionImageCoordinator | None:
        """Find the detections of a camera whose image settings were not found.

        Its detections can still be turned on and off. None if it has none.
        """
        coordinator = HikvisionImageCoordinator(
            self._hass, self._entry, self._shared, [], channel
        )
        data = self._entry.runtime_data
        # During its first refresh: a 401 there stops the others too.
        data.image_coordinators = [*found, coordinator]
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady as err:
            _LOGGER.debug("Unable to read the detections of %s: %s", what, err)
            return None
        finally:
            data.image_coordinators = found
        self._retry_unreached_detections(coordinator)
        if not coordinator.detections and not coordinator.unreached_detections:
            # Read, with none: not one to try again.
            self._detections_absent.add(channel)
        return coordinator if coordinator.detections else None

    async def async_camera(self) -> list[HikvisionImageCoordinator]:
        """Discover the image settings and detections of a standalone camera."""
        coordinators = await self._async_camera_image_settings()
        if coordinators or self._recorder:
            return coordinators
        if (
            coordinator := await self._async_detections_only([], None, self._host)
        ) is None:
            return []
        return [coordinator]

    async def _async_camera_image_settings(self) -> list[HikvisionImageCoordinator]:
        """Discover the image settings of a standalone camera."""
        host = self._host
        try:
            # To its end even if the setup is cancelled: the client is closed after
            # it.
            settings = await self._async_send(self._shared.client.get_image_settings)
        except ISAPIAuthError as err:
            if err.status_code == 401:
                raise await self._async_rejected() from err
            if await self._async_found_a_recorder():
                return []
            _LOGGER.warning(
                "Not allowed to read the image settings of %s: %s", host, err
            )
            return []
        except ISAPIConnectionError as err:
            _LOGGER.warning("Unable to read the image settings of %s: %s", host, err)
            self._retry(READ_CAMERA)
            return []
        except ISAPIError as err:
            if await self._async_found_a_recorder():
                return []
            if isinstance(err, ISAPINotSupportedError):
                _LOGGER.debug("%s does not support image settings now", host)
                if _may_work_later(err):
                    self._retry(READ_CAMERA)
            else:
                _LOGGER.warning(
                    "Unable to read the image settings of %s: %s", host, err
                )
                if _may_work_later(err):
                    self._retry(READ_CAMERA)
            return []
        except HomeAssistantError:
            # What stops the setup.
            raise
        except Exception:
            # Optional: the video and events go on without the image settings.
            _LOGGER.exception("Unexpected error reading the image settings of %s", host)
            return []
        # Also if it lists none: a setting that fails later is not a recorder's.
        _async_record_camera_endpoints(self._hass, self._entry)
        coordinator = HikvisionImageCoordinator(
            self._hass, self._entry, self._shared, settings
        )
        if not await self._async_first_refresh(coordinator, host, READ_CAMERA):
            return []
        return [coordinator]

    async def _async_found_a_recorder(self) -> bool:
        """Return whether the device is a recorder, set up again as one if it is.

        Some recorders report the type of a camera, but list the cameras attached
        to them on the NVR's endpoints.
        """
        data = self._entry.runtime_data
        if _id_made_up_anew(self._entry, data):
            # Its ID is made up anew at each connection: set up again, its entities
            # would be registered under yet another one.
            return False
        if _async_had_camera_settings(self._hass, self._entry):
            # A camera, whose endpoints only fail for now.
            return False
        if not await self._async_list_image_channels(quiet=True):
            return False
        self._async_set_up_as_a_recorder()
        self._recorder = True
        return True

    async def async_device_controls(
        self, coordinators: list[HikvisionImageCoordinator]
    ) -> HikvisionDeviceCoordinator | None:
        """Find the alarm inputs and outputs, and the holiday mode, of the device.

        Its own, not those of the cameras attached to an NVR. None if it has none.
        """
        coordinator = HikvisionDeviceCoordinator(self._hass, self._entry, self._shared)
        data = self._entry.runtime_data
        # During its first refresh: a 401 there stops the others too.
        data.image_coordinators = [*coordinators, coordinator]
        try:
            if not await self._async_first_refresh(
                coordinator, f"the controls of {self._host}", READ_DEVICE
            ):
                return None
        finally:
            data.image_coordinators = coordinators
        # Also with nothing found: what the device did not give now may come later.
        for probe in read_device_lists(coordinator.unreached_lists):
            self._retry(probe)
        return coordinator if coordinator.found else None

    @callback
    def _async_set_up_as_a_recorder(self) -> None:
        """Record that the device is a recorder, and set it up again as one."""
        _LOGGER.info(
            "%s reports the type of a camera but is a recorder: setting it up as an "
            "NVR",
            self._host,
        )
        _async_record_recorder(self._hass, self._entry)
        # Once this setup ends: a reload waits for it.
        self._hass.config_entries.async_schedule_reload(self._entry.entry_id)

    # The cameras the NVR lists as disabled.
    _disabled_image_channels: frozenset[int] = frozenset()

    async def _async_list_image_channels(
        self, *, quiet: bool
    ) -> list[ImageChannelInfo]:
        """Return the enabled cameras an NVR lists, or none if it cannot list them.

        With ``quiet`` a failure to list them is only logged for debugging, as the
        device may simply not be an NVR.
        """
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
                self._retry(LIST_CHANNELS)
            if quiet or isinstance(err, ISAPINotSupportedError):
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
        self._listed = True
        self._disabled_image_channels = frozenset(
            image_channel.id
            for image_channel in image_channels
            if image_channel.enabled is False
        )
        return [
            image_channel
            for image_channel in image_channels
            if image_channel.enabled is not False
        ]

    async def _async_a_camera_after_all(self) -> bool:
        """Return whether a device set up as a recorder is a camera, set up again.

        One recorded under a made-up ID, which reports the type of a camera: a
        camera that replaced it, with a made-up ID too, cannot be told apart by
        its ID. Its camera endpoints answer: it is then set up again as a camera.
        An error keeps it a recorder; tried again if it may only have been busy.
        """
        entry = self._entry
        if not _maybe_a_camera_after_all(entry):
            return False
        try:
            await self._async_send(self._shared.client.get_image_settings)
        except ISAPIAuthError as err:
            if err.status_code == 401:
                raise await self._async_rejected() from err
            return False
        except ISAPIError as err:
            self._maybe_a_busy_camera = _may_work_later(err)
            return False
        except HomeAssistantError:
            # What stops the setup.
            raise
        except Exception:
            # Optional, as the other reads: the recorder setup goes on.
            _LOGGER.exception(
                "Unexpected error reading the camera endpoints of %s", self._host
            )
            return False
        _async_set_up_as_a_camera(self._hass, entry)
        self._hass.config_entries.async_schedule_reload(entry.entry_id)
        return True

    async def async_nvr_cameras(self) -> list[HikvisionImageCoordinator]:
        """Discover the image settings of the cameras attached to an NVR.

        And the detections of each, also of a camera whose image settings were not
        found. One after the other, each taking up to the client's timeout if it
        does not answer: once past NVR_DISCOVERY_TIME, those left are tried again
        later. The slow ones last, so that the next setup gets further.
        """
        host = self._host
        if await self._async_a_camera_after_all():
            return []
        coordinators: list[HikvisionImageCoordinator] = []
        video_channels = self._entry.runtime_data.channels
        listed = [
            image_channel.id
            for image_channel in await self._async_list_image_channels(quiet=False)
            # Not one whose video the NVR turned off, which has no camera either.
            # One whose video is not known is kept.
            if not (
                (video := video_channels.get(image_channel.id)) is not None
                and video.enabled is False
            )
        ]
        if not listed and self._maybe_a_busy_camera:
            # No channel confirms it is a recorder: its camera endpoints are asked
            # again later.
            self._retry(READ_CAMERA)
        # And the enabled video channels of the NVR it does not list, all of them
        # without a list: their detections can still be turned on and off.
        unlisted = sorted(
            channel
            for channel, video_channel in self._entry.runtime_data.channels.items()
            if video_channel.enabled
            and channel not in listed
            # Turned off on the NVR, also when its video input is not.
            and channel not in self._disabled_image_channels
        )
        slow = self._hass.data.setdefault(_SLOW_CHANNELS, {}).setdefault(
            self._entry.entry_id, set()
        )
        turns = self._hass.data.setdefault(_CHANNEL_TURNS, {}).setdefault(
            self._entry.entry_id, {}
        )
        read, absent = self._cameras_read()
        # Not asked again by the retry: they have nothing to read for good, and each
        # would be refused, and logged, again.
        retrying = self._entry.entry_id in self._hass.data.get(_RETRY_RELOADS, set())
        self._hass.data.get(_RETRY_RELOADS, set()).discard(self._entry.entry_id)
        # Those no setup read yet first, with those read without some of their
        # detections, then the slow ones. The one tried longest ago first among
        # equals, so that each setup that runs out of time tries others again.
        # A camera kept without its image settings asked for, as it was not listed
        # then, is read again now that it is.
        for channel in listed:
            if channel in read and not read[channel].image_asked:
                del read[channel]
        channels = sorted(
            (
                channel
                for channel in (*listed, *unlisted)
                if not (retrying and channel in absent)
            ),
            key=lambda channel: (
                channel in read and not read[channel].unreached,
                channel in slow,
                turns.get(channel, 0),
            ),
        )
        deadline = self._hass.loop.time() + NVR_DISCOVERY_TIME.total_seconds()
        timed: tuple[int, float] | None = None
        for index, channel in enumerate(channels):
            _note_slow(slow, timed, self._hass.loop.time())
            timed = None
            if index and self._hass.loop.time() >= deadline:
                left = [
                    channel
                    for channel in channels[index:]
                    if channel not in read and channel not in absent
                ]
                # As an earlier setup read them: the polling reads them again.
                coordinators.extend(
                    self._coordinator_read_before(channel, read[channel])
                    for channel in channels[index:]
                    if channel in read
                )
                if left:
                    _LOGGER.warning(
                        "Reading the image settings of the cameras of %s took too"
                        " long: the %d left are tried again later",
                        host,
                        len(left),
                    )
                for channel in left:
                    # Its detections too: its image settings may never be read.
                    self._retry(read_detections(list(DETECTIONS), channel))
                    if channel in listed:
                        self._retry(read_channel(channel))
                break
            turns[channel] = max(turns.values(), default=0) + 1
            timed = (channel, self._hass.loop.time())
            what = f"channel {channel} of {host}"
            coordinator = None
            if (
                channel in listed
                and (
                    coordinator := await self._async_channel_image_settings(
                        coordinators, channel, what
                    )
                )
                is None
            ):
                # Read after the others next time, however fast it failed.
                slow.add(channel)
                timed = None
            if coordinator is None:
                coordinator = await self._async_detections_only(
                    coordinators, channel, what
                )
            read.pop(channel, None)
            if coordinator is None:
                if channel in self._detections_absent and (
                    (self._listed and channel not in listed)
                    or channel in self._image_absent
                ):
                    # Nothing to read, for good: a later setup out of time, or the
                    # retry, leaves it out.
                    absent.add(channel)
                # Otherwise its detections may still be found: tried again, not
                # taken as having nothing to read.
                slow.add(channel)
                timed = None
                continue
            absent.discard(channel)
            coordinators.append(coordinator)
            if (
                channel in listed
                and not coordinator.settings
                and channel not in self._image_absent
            ):
                # Its image settings are still to read: not kept, so that the next
                # setup reads it first, as the retry of this one would have.
                continue
            _keep_read(read, channel, coordinator, image_asked=channel in listed)
        _note_slow(slow, timed, self._hass.loop.time())
        self._entry.runtime_data.image_coordinators = coordinators
        return coordinators

    def _cameras_read(self) -> tuple[dict[int, _CameraRead], set[int]]:
        """Return what earlier setups read of the cameras of this recorder.

        And those found to have nothing to read.
        """
        data = self._entry.runtime_data
        # With these settings, and the same recorder: another one at the address
        # has other cameras. One made up anew at each connection is the entry's.
        reader = (
            data.connection,
            data.device_id if data.random_stream_id else data.stream_id,
        )
        cameras_read = self._hass.data.setdefault(_CAMERAS_READ, {})
        kept = cameras_read.get(self._entry.entry_id)
        if kept is None or kept[0] != reader:
            kept = cameras_read[self._entry.entry_id] = (reader, {}, set())
        return kept[1], kept[2]

    def _coordinator_read_before(
        self, channel: int, kept: _CameraRead
    ) -> HikvisionImageCoordinator:
        """Return the coordinator of a camera an earlier setup read.

        Unavailable still if its last poll failed: no read succeeded since.
        """
        coordinator = HikvisionImageCoordinator(
            self._hass, self._entry, self._shared, kept.settings, channel
        )
        coordinator.detections = kept.detections
        # Read again later, as the setup that read the camera would have.
        coordinator.unreached_detections = list(kept.unreached)
        self._retry_unreached_detections(coordinator)
        coordinator.async_set_updated_data(kept.values)
        coordinator.last_update_success = kept.success
        _keep_read(
            self._cameras_read()[0], channel, coordinator, image_asked=kept.image_asked
        )
        return coordinator

    async def _async_channel_image_settings(
        self, found: list[HikvisionImageCoordinator], channel: int, what: str
    ) -> HikvisionImageCoordinator | None:
        """Discover the image settings of a camera attached to an NVR."""
        client = self._shared.client
        try:
            settings = await self._async_send(
                partial(client.get_image_settings, channel, proxy=True)
            )
        except ISAPINotSupportedError as err:
            # The NVR may list a camera that it cannot proxy, or not now.
            _LOGGER.debug("%s has no image settings: %s", what, err)
            if _may_work_later(err):
                self._retry(read_channel(channel))
            else:
                self._image_absent.add(channel)
            return None
        except ISAPIError as err:
            if isinstance(err, ISAPIAuthError) and err.status_code == 401:
                raise await self._async_rejected() from err
            _LOGGER.warning("Unable to read the image settings of %s: %s", what, err)
            if _may_work_later(err):
                self._retry(read_channel(channel))
            else:
                self._image_absent.add(channel)
            return None
        except HomeAssistantError:
            # What stops the setup.
            raise
        except Exception:
            # The others, the video and the events go on without it.
            _LOGGER.exception("Unexpected error reading the image settings of %s", what)
            return None
        if not settings:
            # Read, with none: as one that has none, its detections are kept.
            self._image_absent.add(channel)
        coordinator = HikvisionImageCoordinator(
            self._hass, self._entry, self._shared, settings, channel
        )
        # Before its first refresh: a 401 there stops the others too.
        self._entry.runtime_data.image_coordinators = [*found, coordinator]
        if await self._async_first_refresh(
            coordinator, what, read_channel(channel), self._image_absent
        ):
            return coordinator
        self._entry.runtime_data.image_coordinators = found
        return None


def _keep_read(
    read: dict[int, _CameraRead],
    channel: int,
    coordinator: HikvisionImageCoordinator,
    *,
    image_asked: bool,
) -> None:
    """Keep what is read of a camera, as its polls and writes change it.

    A setup out of time restores it: older values would show until the next poll,
    and a failed poll as a success.
    """

    @callback
    def _async_update() -> None:
        if coordinator.data is not None:
            read[channel] = _CameraRead(
                coordinator.settings,
                coordinator.data,
                coordinator.detections,
                list(coordinator.unreached_detections),
                coordinator.last_update_success,
                image_asked,
            )

    _async_update()
    coordinator.on_update = _async_update


def _note_slow(slow: set[int], timed: tuple[int, float] | None, now: float) -> None:
    """Note whether the camera read last took long: those are read last next time."""
    if timed is not None:
        channel, started = timed
        if now - started >= SLOW_CHANNEL_TIME.total_seconds():
            slow.add(channel)
        else:
            slow.discard(channel)


async def _async_close_image_settings(data: HikvisionData) -> None:
    """Stop the polling of every camera, then close the client they share.

    The client is closed once no request is using it.
    """
    coordinators = data.image_coordinators
    for coordinator in coordinators[1:]:
        await coordinator.async_shutdown()
    if coordinators:
        await coordinators[0].async_close()


def _refused(err: BaseException) -> bool:
    """Return whether a read was not allowed, with the password taken: a 403.

    The causes are followed, as the first refresh wraps the error of the camera.
    """
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, ISAPIAuthError):
            return cause.status_code == 403
        cause = cause.__cause__
    return False


def _may_work_later(err: BaseException) -> bool:
    """Return whether a failed read may work if it is tried again later.

    Only a camera that could not be reached, or answered that it cannot serve the
    request now (an HTTP 5xx is how a busy camera answers, a 408 or 429 one that
    timed out or limits its rate), may answer later. One
    that does not allow the read, or does not have it, will not change its mind,
    and neither will an answer that could not be read: trying again would only
    reload the entry, and restart its event stream, every few minutes.

    The first refresh wraps the error of the camera, so the causes are followed.
    """
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, ISAPIConnectionError):
            return True
        if isinstance(cause, ISAPINotSupportedError):
            # "serviceUnavailable", a 503, is a busy one; a 501 is not there.
            return cause.status_code == 503
        if isinstance(cause, ISAPIError):
            return (
                not isinstance(cause, ISAPIAuthError)
                and cause.status_code is not None
                and (cause.status_code >= 500 or cause.status_code in (408, 429))
            )
        cause = cause.__cause__
    return False


# Reads again a part of the image settings that could not be read: the requests to
# make one after the other, each with the client given to it. They are separate, so
# that nothing more is sent once the password is known to be refused.
type _Step = Callable[[ISAPIClient], object]
type _Probe = tuple[_Step, ...]


class _RetryStale(Exception):
    """Nothing more was wanted from the retry while a step of it waited to run."""


def _get_settings(client: ISAPIClient) -> None:
    """Read the image settings of a standalone camera."""
    client.get_image_settings()


def _get_values(client: ISAPIClient) -> None:
    """Read the image values of a standalone camera."""
    client.get_image_values()


def _get_channels(client: ISAPIClient) -> bool:
    """List the image channels of an NVR; return whether it lists a camera."""
    return any(
        channel.enabled is not False
        for channel in client.get_image_channels(proxy=True)
    )


def _get_channel_settings(client: ISAPIClient, channel: int) -> None:
    """Read the image settings of a camera attached to an NVR."""
    client.get_image_settings(channel, proxy=True)


def _get_channel_values(client: ISAPIClient, channel: int) -> None:
    """Read the image values of a camera attached to an NVR."""
    client.get_image_values(channel, proxy=True)


@callback
def _async_forget_another_recorder(
    hass: HomeAssistant, entry: HikvisionConfigEntry, stream_id: str, random_id: bool
) -> None:
    """Find out again whether a device at the entry's address is a recorder.

    Not the one recorded as one: it gives another ID than the recorder did, or
    makes one up where the recorder gave its own. A made-up one tells nothing of a
    recorder recorded under one.
    """
    recorded = entry.data.get(CONF_RECORDER_ID)
    if (
        entry.data.get(CONF_RECORDER)
        and recorded != stream_id
        # One recorded under a made-up ID gave none to compare with: found out
        # again only for a device that gives its own. A made-up one is not the
        # recorder whose ID is known.
        and (recorded is not None or not random_id)
    ):
        hass.config_entries.async_update_entry(
            entry,
            data={
                key: value
                for key, value in entry.data.items()
                if key not in (CONF_RECORDER, CONF_RECORDER_ID)
            },
        )


@callback
def _async_record_recorder(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Record that a device that reports the type of a camera is a recorder.

    With the ID it gives, unless a made-up one. Not once new connection settings
    were saved: the device may be another.
    """
    if connection_replaced(entry):
        return
    data = entry.runtime_data
    _LOGGER.info(
        "%s reports the type of a camera but is a recorder: setting it up as an NVR",
        data.host,
    )
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_RECORDER: True,
            **({} if data.random_stream_id else {CONF_RECORDER_ID: data.stream_id}),
        },
    )


def _maybe_a_camera_after_all(entry: HikvisionConfigEntry) -> bool:
    """Return whether a device set up as a recorder may be a camera that replaced it.

    One recorded under a made-up ID, which reports the type of a camera: a camera
    with a made-up ID too cannot be told apart by its ID, only by its endpoints.
    """
    return (
        bool(entry.data.get(CONF_RECORDER))
        and entry.data.get(CONF_RECORDER_ID) is None
        and entry.runtime_data.device_type != "NVR"
    )


@callback
def _async_set_up_as_a_camera(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Record that a device set up as a recorder is a camera: its endpoints answer.

    Not once new connection settings were saved: the device may be another.
    """
    if connection_replaced(entry):
        return
    hass.config_entries.async_update_entry(
        entry,
        data={
            key: value
            for key, value in entry.data.items()
            if key not in (CONF_RECORDER, CONF_RECORDER_ID)
        },
    )
    _async_record_camera_endpoints(hass, entry)


@callback
def _async_camera_settings_read(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> bool:
    """Record a camera whose settings a retry read; return whether to set it up again.

    A camera, also if its values fail now, as the setup records it. One set up as
    a recorder is set up again as a camera at once, as the setup does.
    """
    _async_record_camera_endpoints(hass, entry)
    if not _maybe_a_camera_after_all(entry):
        return False
    _async_set_up_as_a_camera(hass, entry)
    return True


@callback
def _async_listed_to_set_up(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    data: HikvisionData,
    found: object,
    list_failed: bool,
) -> bool:
    """Return whether the channels a retry listed are worth setting the entry up again.

    With no camera, only an NVR whose list failed at setup: it may connect them
    later. Not one listed only because the camera's endpoints failed: nothing
    changed, and each retry would reload it. A device not set up as an NVR is
    taken for a recorder only as the setup would: otherwise the camera's error
    stands.
    """
    if not found:
        return data.is_nvr and list_failed
    return data.is_nvr or not (
        _async_had_camera_settings(hass, entry) or _id_made_up_anew(entry, data)
    )


class _CheckedClient:
    """A client whose requests are each checked first, by a check that raises."""

    def __init__(self, client: ISAPIClient, check: Callable[[], None]) -> None:
        """Initialize the client."""
        self._client = client
        self._check = check

    def __getattr__(self, name: str) -> Any:
        """Return the request, checked when it is made."""
        request = getattr(self._client, name)

        def _checked(*args: Any, **kwargs: Any) -> Any:
            self._check()
            return request(*args, **kwargs)

        return _checked


def _get_detections(
    client: ISAPIClient, detections: tuple[str, ...], channel: int
) -> None:
    """Read detections the camera could not be reached for, until one answers.

    One that is read, or that the camera has but could not read now, is found:
    the setup that follows finds it again. Raise when none is found: the error of
    the connection at the first one still out of reach, as the next ones would
    each wait as long, else that none is supported.
    """
    for detection in detections:
        try:
            client.get_detection_enabled(detection, channel)
        except ISAPIConnectionError:
            # Left to the next retry.
            raise
        except ISAPIAuthError as err:
            if err.status_code == 401:
                raise
            # Not allowed for this user: as if the camera did not have it.
        except ISAPINotSupportedError as err:
            if err.status_code == 503:
                # Busy: the camera has it, as for the errors below.
                return
        except ISAPIError:
            return
        else:
            return
    raise ISAPINotSupportedError("None of the detections is supported")


def read_detections(detections: list[str], channel: int) -> _Probe:
    """Return the probe of detections the camera could not be reached for."""
    return (partial(_get_detections, detections=tuple(detections), channel=channel),)


def _get_device_ports(client: ISAPIClient) -> None:
    """Read the alarm inputs and outputs of the device."""
    client.get_output_ports()
    client.get_input_ports()


def _get_device_list(client: ISAPIClient, name: str, proxy: bool) -> bool:
    """Read one list of the device's controls: its outputs, inputs or holidays.

    Return whether it has any: an empty one sets nothing up.
    """
    if name == OUTPUT_LIST:
        return bool(client.get_output_ports(proxy=proxy))
    if name == INPUT_LIST:
        return bool(client.get_input_ports(proxy=proxy))
    return bool(client.get_holidays())


def read_device_lists(unreached: list[tuple[str, bool]]) -> list[_Probe]:
    """Return a probe for each list of the device's controls not got at setup."""
    return [
        (partial(_get_device_list, name=name, proxy=proxy),)
        for name, proxy in unreached
    ]


READ_CAMERA: _Probe = (_get_settings, _get_values)
READ_DEVICE: _Probe = (_get_device_ports,)
LIST_CHANNELS: _Probe = (_get_channels,)


def read_channel(channel: int) -> _Probe:
    """Return the probe of a camera attached to an NVR."""
    return (
        partial(_get_channel_settings, channel=channel),
        partial(_get_channel_values, channel=channel),
    )


def _id_made_up_anew(entry: HikvisionConfigEntry, data: HikvisionData) -> bool:
    """Return whether the device made up another ID than the one the entry keeps.

    Set up again as a recorder, its entities would be registered under yet another
    one, made up at that connection.
    """
    return data.random_stream_id and data.device_id != str(entry.unique_id)


@callback
def _nothing_found(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    probe: _Probe,
    found: object,
    list_failed: bool,
) -> bool:
    """Return whether a probe that worked found nothing to set the entry up again for.

    A list of controls the device gave empty. Nor channels not worth it (see
    _async_listed_to_set_up).
    """
    if getattr(probe[0], "func", None) is _get_device_list:
        return not found
    return probe is LIST_CHANNELS and not _async_listed_to_set_up(
        hass, entry, entry.runtime_data, found, list_failed
    )


@callback
def _async_check_for_a_recorder(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    probe: _Probe,
    queue: list[_Probe],
) -> None:
    """List the channels next if the camera's endpoints failed, as the setup does.

    A recorder that reports a camera type answers them with an error, a 403 too.
    """
    if (
        probe is READ_CAMERA
        and LIST_CHANNELS not in queue
        and not _async_had_camera_settings(hass, entry)
    ):
        queue.append(LIST_CHANNELS)


def _run_step(step: _Step, client: ISAPIClient, title: str) -> object:
    """Run a step of a probe; an unexpected error is one that will not work.

    Dropped then, as an error that does not work later: the other probes are
    still tried, now and later.
    """
    try:
        return step(client)
    except ISAPIError, _RetryStale:
        # Nothing more is wanted: also once the client found it between requests.
        raise
    except Exception as err:
        _LOGGER.exception(
            "Unexpected error reading again the image settings of %s", title
        )
        raise ISAPIError(f"Unexpected error: {err}") from err


async def _async_close_retry_client(
    hass: HomeAssistant, title: str, client: ISAPIClient
) -> None:
    """Close a client of a retry, also one made for a retry cancelled meanwhile.

    Tried again until it closes, as nothing else knows it.
    """
    try:
        await ClientCloser(hass, title, client).async_close()
    except Exception:
        _LOGGER.exception("Error closing the image settings client of %s", title)


@callback
def _async_retry_image_settings_later(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    probes: list[_Probe],
    client_args: tuple[Any, ...],
) -> None:
    """Try again, later, to read what the device did not give.

    The camera may only have been busy or restarting, and without this its image
    entities would be missing until the integration is reloaded by hand. Reloading
    stops the event stream and starts it again, and a camera that stays out of reach
    would do it every time: so what failed is read again, every few minutes, with a
    client of its own, and the entry is reloaded only once something can be read.
    One retry per entry; it goes with the entry, which an unload or a failed setup
    ends.
    """
    pending = list(probes)
    # The setup's, not a fallback a retry added: that one would reload the entry.
    list_failed = LIST_CHANNELS in probes
    running = False
    data = entry.runtime_data

    def _replaced() -> bool:
        """Return whether the retry's setup is no longer the one to deal with."""
        # The settings the entry has now are not the ones this retry sends.
        return (
            hass.is_stopping
            or _connection_settings(entry) != data.connection
            or getattr(entry, "runtime_data", None) is not data
        )

    def _stale() -> bool:
        """Return whether nothing more is wanted from the retry.

        Read from the executor too: plain reads.
        """
        # A request would send a rejected password again, and a reload would cancel
        # the reauthentication that waits for a new one. A probe that ends after
        # the entry was unloaded, or once it began to unload, must not bring it back,
        # nor send the settings the entry no longer has.
        return (
            _replaced()
            or entry.state is not ConfigEntryState.LOADED
            or data.stream_stop is not None
            or data.login_rejected
            # Set in the worker that got a 401, before the loop deals with it.
            or data.rejected_in_a_worker
            # Set by pyHik in the stream's thread, before the callback that marks
            # the login rejected has run.
            or data.camera.stream_auth_failed
            or any(c.credentials_rejected for c in data.image_coordinators)
        )

    _async_close_client = partial(_async_close_retry_client, hass, entry.title)

    def _check() -> None:
        """Raise if nothing more is wanted from the retry."""
        if _stale():
            raise _RetryStale

    def _step_unless_stale(step: _Step, client: ISAPIClient) -> object:
        """Run a step, unless nothing more is wanted from the retry.

        A busy executor can start it late, after the check before it was handed
        over: once the password was rejected, the entry began to unload, or its
        settings changed. Checked before each of its requests too: a step can make
        several, as for the detections.
        """
        _check()
        return _run_step(
            step, cast(ISAPIClient, _CheckedClient(client, _check)), entry.title
        )

    async def _async_probe() -> None:
        nonlocal pending
        client = await async_run_to_end(
            hass, ISAPIClient, *client_args, on_result=_async_close_client
        )
        try:
            recovered = False
            still_failing: list[_Probe] = []
            # Grows when a camera that was busy turns out to be a recorder. The
            # camera's endpoints first: once they answer, it is not one.
            queue = sorted(pending, key=lambda probe: probe is LIST_CHANNELS)
            for probe in queue:
                if recovered:
                    # The reload reads them all again: no request left to wait for.
                    break
                for index, step in enumerate(probe):
                    _check()
                    try:
                        # A 401 is marked in the worker: a request queued behind
                        # it does not send the password again.
                        found = await async_run_to_end(
                            hass,
                            run_marking_rejection,
                            data,
                            _step_unless_stale,
                            step,
                            client,
                        )
                    except ISAPIAuthError as err:
                        if err.status_code == 401:
                            pending = []
                            # Also while the entry unloads: if the unload fails, it
                            # asks for new credentials then.
                            if not _replaced() and not data.login_rejected:
                                await async_complete(_async_login_rejected(hass, entry))
                            return
                        # It does not allow it, and will not change its mind.
                        _async_check_for_a_recorder(hass, entry, probe, queue)
                        break
                    except ISAPIError as err:
                        _async_check_for_a_recorder(hass, entry, probe, queue)
                        if _may_work_later(err):
                            still_failing.append(probe)
                        break
                    if probe is READ_CAMERA and index == 0:
                        _check()
                        if _async_camera_settings_read(hass, entry):
                            recovered = True
                            break
                else:
                    if _nothing_found(hass, entry, probe, found, list_failed):
                        continue
                    if probe is LIST_CHANNELS and not data.is_nvr:
                        # It may not be the same device any more.
                        _check()
                        # As the setup does: set up again as an NVR at once.
                        _async_record_recorder(hass, entry)
                    recovered = True
            pending = [] if recovered else still_failing
            # The last probe took time: check again before reloading.
            if recovered and not _stale():
                hass.data.setdefault(_RETRY_RELOADS, set()).add(entry.entry_id)
                hass.config_entries.async_schedule_reload(entry.entry_id)
        except _RetryStale:
            pending = []
        finally:
            await _async_close_client(client)

    @callback
    def _async_retry(_now: datetime) -> None:
        nonlocal running
        if not pending or running or _stale():
            return
        running = True

        async def _async_run() -> None:
            nonlocal running
            try:
                await _async_probe()
            finally:
                running = False

        entry.async_create_background_task(
            hass, _async_run(), f"{DOMAIN} image settings retry"
        )

    entry.async_on_unload(
        async_track_time_interval(hass, _async_retry, IMAGE_SETTINGS_RETRY_INTERVAL)
    )


async def async_remove_entry(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Forget what is kept for the next setups of the entry, its password too."""
    for kept in (_SLOW_CHANNELS, _CHANNEL_TURNS, _CAMERAS_READ):
        hass.data.get(kept, {}).pop(entry.entry_id, None)
    hass.data.get(_RETRY_RELOADS, set()).discard(entry.entry_id)
    # The wait to ask for new credentials, with the settings refused and their
    # password: it would only end at its next check.
    async_end_reauth_wait(hass, entry)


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
        data = entry.runtime_data
        data.unload_failed = True
        # A camera removed later waits for what got its source again.
        data.source_users_deadline = None
        if (
            not await async_retire_replaced_connection(hass, entry)
            and data.reload_wanted
        ):
            # The flow that asked for the reload said it worked.
            async_ask_for_a_restart(hass, entry)
        if data.stream_rejection_deferred > data.refusals_checked and _reauth_wanted(
            hass, entry, data.connection
        ):
            # Refused while unloading, with no image settings to resume it. Not
            # once the same settings were checked with the device meanwhile.
            log_credentials_rejected(entry)
            async_start_reauth(hass, entry)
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
            except Exception:
                # The platforms are gone: the entry is unloaded. The stop is tried
                # again later, and by the next setup before it connects.
                _LOGGER.exception("Error stopping the event stream of %s", entry.title)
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
    reload applying them has aborted the reauthentication flows already. Nor once
    the entry was removed: what still runs of it, such as its stream, asks for
    nothing.
    """
    return (
        not hass.is_stopping
        and not entry_removed(hass, entry)
        and _connection_settings(entry) == connection
    )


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


@callback
def _connection_refused_error(
    hass: HomeAssistant, entry: HikvisionConfigEntry, connection: dict[str, object]
) -> HomeAssistantError:
    """Return the error of a setup whose first connection the device refused.

    Its credentials are asked for also once a form that keeps Home Assistant from
    asking is closed, as for a refusal later on.
    """
    if _reauth_wanted(hass, entry, connection):
        async_start_reauth(hass, entry, connection)
    return _auth_failed_error(hass, entry, connection)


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
    """Show the entities of a connection that was retired as unavailable.

    Those of the device's controls, alarms and holidays, say what any entity does:
    not every device has image settings.
    """
    for coordinator in data.image_coordinators:
        coordinator.async_show_error(
            UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=(
                    "restart_required"
                    if isinstance(coordinator, HikvisionDeviceCoordinator)
                    else "image_settings_retired"
                ),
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
