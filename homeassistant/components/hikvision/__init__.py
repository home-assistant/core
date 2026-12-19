"""The Hikvision integration."""

import asyncio
from dataclasses import dataclass, field
import logging
import uuid
from xml.etree.ElementTree import ParseError

from pyhik.constants import SENSOR_MAP
from pyhik.hikvision import HikCamera, VideoChannel, get_video_channels
from pyhik.isapi import ISAPIAuthError, ISAPIClient, ISAPIError, ISAPINotSupportedError
import requests

from homeassistant.config_entries import ConfigEntry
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
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .const import CONF_CONFIRMED_ID, DOMAIN, ISSUE_ENTRY_ID, SOURCE_USERS_TIMEOUT
from .coordinator import (
    HikvisionImageCoordinator,
    async_mark_login_rejected,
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

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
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
    host: str
    username: str
    password: str
    channels: dict[int, VideoChannel] = field(default_factory=dict)
    image_coordinator: HikvisionImageCoordinator | None = None
    # The stop of the event stream, shared by everything that stops it
    stream_stop: asyncio.Future[None] | None = None
    # Set once the device rejected the credentials of this setup: nothing more is
    # sent with them, as repeated failed logins can lock the account.
    login_rejected: bool = False
    # Set by the worker whose request got a 401, before the loop records it: a
    # snapshot queued behind that request must not send the password meanwhile.
    rejected_in_a_worker: bool = False
    # When an unload stops waiting for what got the stream source of the cameras:
    # one wait for all of them, as Home Assistant removes them one after the other.
    source_users_deadline: float | None = None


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
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    ssl = entry.data[CONF_SSL]
    # Entries created before the option existed only verified when using SSL
    verify_ssl = entry.data.get(CONF_VERIFY_SSL, ssl)

    protocol = "https" if ssl else "http"
    url = f"{protocol}://{host}"

    try:
        camera = await hass.async_add_executor_job(
            HikCamera, url, port, username, password, verify_ssl
        )
    except requests.exceptions.RequestException as err:
        raise ConfigEntryNotReady(f"Unable to connect to {host}") from err

    if (camera_id := camera.get_id) is None:
        if camera.auth_failed:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        raise ConfigEntryNotReady(f"Unable to get device ID from {host}")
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

    # For NVRs, fetch video channel information
    channels: dict[int, VideoChannel] = {}
    if device_type == "NVR":
        channel_list = await hass.async_add_executor_job(
            get_video_channels, host, port, username, password, ssl, verify_ssl
        )
        channels = {ch.id: ch for ch in channel_list}
        _LOGGER.debug("Found %d video channels", len(channels))

    entry.runtime_data = HikvisionData(
        camera=camera,
        device_id=device_id,
        stream_id=stream_id,
        device_name=device_name,
        device_type=device_type,
        host=host,
        username=username,
        password=password,
        channels=channels,
    )

    _LOGGER.debug(
        "Device %s (type=%s) initial event_states: %s",
        device_name,
        device_type,
        camera.current_event_states,
    )

    # For NVRs or devices with no detected events, try to fetch events from ISAPI
    # Use broader notification methods for NVRs since they often use 'record' etc.
    if device_type == "NVR" or not camera.current_event_states:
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

        await hass.async_add_executor_job(fetch_and_inject_nvr_events)

    # Image settings are only read from standalone cameras. Before the event
    # stream starts: nothing needs stopping if the camera rejects the credentials.
    if device_type != "NVR":
        entry.runtime_data.image_coordinator = await _async_setup_image_settings(
            hass, entry, host, port, username, password, ssl, verify_ssl
        )

    # Start the event stream
    await hass.async_add_executor_job(camera.start_stream)

    # This setup's: an unload waiting for the same stop can end first, and remove it
    # from the entry.
    data = entry.runtime_data

    async def _async_stop() -> None:
        # Home Assistant does not unload the entry when it stops: the image settings
        # client is closed here too.
        try:
            await async_stop_stream(hass, data)
        finally:
            await _async_close_image_settings(data)

    async def _async_stop_stream(event: Event) -> None:
        await _async_stop()

    # pyHik's stream thread is non-daemonic and publishes straight into hass, so
    # it has to be joined before the event loop closes. Starting it yields, so
    # the stop event may already have been fired by the time we get here, and
    # listening for it now would never hear it.
    if hass.is_stopping:
        await _async_stop()
        # Closed, and set up again with the next start.
        entry.runtime_data.image_coordinator = None
        raise ConfigEntryNotReady("Home Assistant is stopping")

    # The entry can be unloaded after the stop, when a one-time listener is gone.
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_stop_stream)
    )

    # Register the main device before platforms that use via_device
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, device_id)},
        name=device_name,
        manufacturer="Hikvision",
        model=device_type,
    )
    # Also if the setup fails, or is cancelled, before the platforms moved them.
    entry.async_on_unload(lambda: async_restore_device_disabled(hass, entry))
    if made_up:
        async_link_to_kept_devices(
            hass, entry, device_id, given_ids, before_platforms=True
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if made_up:
        # The platforms registered the devices of channels none was kept for.
        async_link_to_kept_devices(hass, entry, device_id, given_ids)
    async_restore_device_disabled(hass, entry)
    async_enable_with_former_devices(hass, entry)
    entry.async_on_unload(async_track_former_devices(hass, entry))


async def _async_setup_image_settings(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    host: str,
    port: int,
    username: str,
    password: str,
    ssl: bool,
    verify_ssl: bool,
) -> HikvisionImageCoordinator | None:
    """Discover the image settings of a camera.

    Image settings are an optional extra: a camera that does not offer them, or
    does not allow reading them, simply gets no image entities.
    """
    client = await hass.async_add_executor_job(
        ISAPIClient, host, port, username, password, ssl, verify_ssl
    )
    try:
        settings = await hass.async_add_executor_job(
            run_marking_rejection, entry.runtime_data, client.get_image_settings
        )
    except ISAPINotSupportedError:
        _LOGGER.debug("%s does not support image settings", host)
    except ISAPIAuthError as err:
        if err.status_code == 401:
            # The device rejects the credentials, not just this request.
            async_mark_login_rejected(hass, entry)
            await hass.async_add_executor_job(client.close)
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        _LOGGER.warning("Not allowed to read the image settings of %s: %s", host, err)
    except ISAPIError as err:
        _LOGGER.warning("Unable to read the image settings of %s: %s", host, err)
    else:
        coordinator = HikvisionImageCoordinator(hass, entry, client, settings)
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady as err:
            # The events work without the image settings, so do not hold them back.
            _LOGGER.warning("Unable to read the image values of %s: %s", host, err)
        except ConfigEntryAuthFailed:
            await coordinator.async_close()
            raise
        else:
            # A setup that fails after this, such as the event stream not starting,
            # does not call async_unload_entry, but runs these.
            entry.async_on_unload(coordinator.async_close)
            return coordinator
    await hass.async_add_executor_job(client.close)
    return None


async def async_unload_entry(hass: HomeAssistant, entry: HikvisionConfigEntry) -> None:
    """Unload a config entry."""
    entry.runtime_data.source_users_deadline = hass.loop.time() + SOURCE_USERS_TIMEOUT
    try:
        await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    except BaseException:
        # Still loaded: a camera removed later waits for what got its source again.
        entry.runtime_data.source_users_deadline = None
        raise
    # Now that the platforms are gone, each step even if the one before failed.
    try:
        # Unless a rejected password stopped it already.
        await async_stop_stream(hass, entry.runtime_data)
    finally:
        # Stop the polling, then wait for a request that is still running before
        # the client is closed under it.
        await _async_close_image_settings(entry.runtime_data)


async def _async_close_image_settings(data: HikvisionData) -> None:
    """Stop the polling of the image settings, then close their client.

    The client is closed once no request is using it.
    """
    if (coordinator := data.image_coordinator) is not None:
        await coordinator.async_close()
