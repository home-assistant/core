"""Coordinator for the Bosch Smart Camera integration."""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
import logging
import time
from typing import Any, override

from bosch_shc_camera_client.actions import soft_reset
from bosch_shc_camera_client.cameras import (
    BoschCameraAuthError,
    BoschCameraConnectionError,
    BoschCameraInvalidResponseError,
    Camera,
    CameraModel,
)
from bosch_shc_camera_client.client import BoschCameraClient
from bosch_shc_camera_client.cloud import cloud_set_camera_light
from bosch_shc_camera_client.live_sessions import LiveSessions
from bosch_shc_camera_client.settings import (
    DEFAULT_WHITE_BALANCE,
    AudioSettings,
    LightGroup,
    LightingSwitch,
    LightSwitchGroup,
)
from bosch_shc_camera_client.states import (
    CameraAccountStates,
    FirmwareStatus,
    LightState,
    get_firmware_status,
    get_light_state,
    get_wifi_info,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.ssl import create_no_verify_ssl_context

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# The camera list only changes when the user adds or removes a camera.
SCAN_INTERVAL = timedelta(minutes=5)

# Firmware updates are rolled out over days.
FIRMWARE_SCAN_INTERVAL = timedelta(hours=6)

# The signal strength fluctuates, but a diagnostic value needs no tight polling.
WIFI_SCAN_INTERVAL = timedelta(minutes=10)

# Dashboards request the image often, but the latest event rarely changes.
SNAPSHOT_TTL = 60

type BoschCameraConfigEntry = ConfigEntry[BoschCameraCoordinator]


class BoschCameraCoordinator(DataUpdateCoordinator[dict[str, Camera]]):
    """Fetch the cameras of the account."""

    config_entry: BoschCameraConfigEntry
    _oauth_session: OAuth2Session
    _client: BoschCameraClient
    firmware: BoschFirmwareCoordinator

    def __init__(
        self, hass: HomeAssistant, config_entry: BoschCameraConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.account_states: dict[str, CameraAccountStates] = {}
        self.light_states: dict[str, LightState] = {}
        self.lighting_switches: dict[str, LightingSwitch] = {}
        self._light_writes: defaultdict[str, int] = defaultdict(int)
        self._light_groups_written: defaultdict[str, set[str]] = defaultdict(set)
        self._light_unreachable: set[str] = set()
        self._write_seq = 0
        self._written_at: dict[tuple[str, str], int] = {}
        self.audio_settings: dict[str, AudioSettings] = {}
        self._audio_writes: defaultdict[str, int] = defaultdict(int)
        self._audio_unreachable: set[str] = set()
        self.motion_states: dict[str, bool] = {}
        self._motion_writes: defaultdict[str, int] = defaultdict(int)
        self._motion_unreachable: set[str] = set()
        self._snapshots: dict[str, tuple[float, bytes | None]] = {}
        self._snapshot_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stream_listeners: dict[
            str,
            tuple[Callable[[str | None], None], Callable[[], Awaitable[None]]],
        ] = {}
        # Cameras with an entity that the last camera list no longer had.
        self.delisted_ids: set[str] = set()
        self.live_sessions = LiveSessions(
            async_get_clientsession(hass),
            self.async_get_access_token,
            create_task=self._create_live_task,
            call_later=self._call_later,
            # Building the context reads the CA store, which blocks.
            create_ssl_context=partial(
                hass.async_add_executor_job, create_no_verify_ssl_context
            ),
            on_auth_error=partial(config_entry.async_start_reauth_if_available, hass),
            token_errors=(HomeAssistantError,),
        )

    @callback
    def async_add_stream_listener(
        self,
        camera_id: str,
        session_changed: Callable[[str | None], None],
        stop_stream: Callable[[], Awaitable[None]],
    ) -> CALLBACK_TYPE:
        """Register the camera entity that owns the stream of a camera."""
        self._stream_listeners[camera_id] = (session_changed, stop_stream)

        @callback
        def remove() -> None:
            self._stream_listeners.pop(camera_id, None)

        return remove

    @callback
    def async_session_changed(self, camera_id: str, url: str | None) -> None:
        """Tell the camera entity about a renewed or ended session."""
        if listener := self._stream_listeners.get(camera_id):
            listener[0](url)

    def _create_live_task[_T](
        self, coroutine: Coroutine[Any, Any, _T], name: str
    ) -> asyncio.Task[_T]:
        return self.config_entry.async_create_background_task(
            self.hass, coroutine, f"{DOMAIN} {name}"
        )

    def _call_later(self, delay: float, action: Callable[[], None]) -> CALLBACK_TYPE:
        @callback
        def run(_now: datetime) -> None:
            action()

        return async_call_later(self.hass, delay, run)

    @override
    async def _async_setup(self) -> None:
        """Resolve the OAuth2 implementation and the shared HTTP session."""
        implementation = await async_get_config_entry_implementation(
            self.hass, self.config_entry
        )
        self._oauth_session = OAuth2Session(
            self.hass, self.config_entry, implementation
        )
        self._client = BoschCameraClient(
            async_get_clientsession(self.hass), self._async_get_token
        )

    async def _async_get_token(self) -> str:
        """Return a fresh access token."""
        await self._oauth_session.async_ensure_token_valid()
        return str(self._oauth_session.token[CONF_ACCESS_TOKEN])

    @override
    async def async_shutdown(self) -> None:
        """Close the live sessions and stop updating."""
        await super().async_shutdown()
        await self.live_sessions.async_close_all()

    @override
    async def _async_update_data(self) -> dict[str, Camera]:
        """Fetch the camera list."""
        started = self._write_seq
        try:
            cameras = await self._client.list_cameras()
            # Closed before the states call, whose failure would skip it.
            listed_ids = {camera.id for camera in cameras}
            # A preloaded worker would otherwise keep retrying the closed proxy.
            # Marked first: no new stream may open while the old one stops.
            self.delisted_ids = self._stream_listeners.keys() - listed_ids
            for camera_id in self.delisted_ids:
                if listener := self._stream_listeners.get(camera_id):
                    await listener[1]()
            for camera_id in self.live_sessions.camera_ids - listed_ids:
                await self.live_sessions.async_close(camera_id)
            states = await self._client.get_camera_account_states()
        except BoschCameraAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except (BoschCameraConnectionError, BoschCameraInvalidResponseError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        # A response that predates a write must not undo it, even when it omits
        # the state of a camera that is still listed.
        listed = {camera.id for camera in cameras}
        for (camera_id, field), written in self._written_at.items():
            if (
                written <= started
                or (cached := self.account_states.get(camera_id)) is None
            ):
                continue
            if camera_id in states:
                states[camera_id] = replace(
                    states[camera_id], **{field: getattr(cached, field)}
                )
            elif camera_id in listed:
                states[camera_id] = cached
        self.account_states = states
        self._written_at = {
            key: written
            for key, written in self._written_at.items()
            if written > started
        }
        data = {camera.id: camera for camera in cameras}
        await self._async_update_audio_settings(cameras)
        await self._async_update_light_states(cameras)
        await self._async_update_motion_states(cameras)
        for camera_id in self._snapshots.keys() - data.keys():
            del self._snapshots[camera_id]
            self._snapshot_locks.pop(camera_id, None)
        self._sync_devices(data)
        return data

    async def _async_update_motion_states(self, cameras: list[Camera]) -> None:
        """Poll the motion detection of each camera, isolating failures."""
        # Forget removed cameras so a camera that comes back is logged again.
        listed = {camera.id for camera in cameras}
        self._motion_unreachable &= listed
        for camera_id in self._motion_writes.keys() - listed:
            del self._motion_writes[camera_id]
        polled: dict[str, tuple[int, bool | None]] = {}
        for camera in cameras:
            writes = self._motion_writes[camera.id]
            try:
                settings = await self._client.get_motion_settings(camera.id)
            except BoschCameraAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from err
            except BoschCameraConnectionError, BoschCameraInvalidResponseError:
                if camera.id not in self._motion_unreachable:
                    self._motion_unreachable.add(camera.id)
                    _LOGGER.info(
                        "The motion detection of %s is unreachable", camera.title
                    )
                _LOGGER.debug(
                    "Unable to read the motion detection of a camera", exc_info=True
                )
                enabled = None
            else:
                if camera.id in self._motion_unreachable:
                    self._motion_unreachable.discard(camera.id)
                    _LOGGER.info(
                        "The motion detection of %s is reachable again", camera.title
                    )
                enabled = settings.enabled
            polled[camera.id] = (writes, enabled)
        # A write that finished while polling outdates the polled state, also
        # for cameras polled before the write.
        states: dict[str, bool] = {}
        for camera_id, (writes, enabled) in polled.items():
            if writes != self._motion_writes[camera_id]:
                enabled = self.motion_states.get(camera_id)
            if enabled is not None:
                states[camera_id] = enabled
        self.motion_states = states

    async def async_get_snapshot(self, camera_id: str) -> bytes | None:
        """Return the image of the camera's latest event, cached briefly."""
        async with self._snapshot_locks[camera_id]:
            cached = self._snapshots.get(camera_id)
            if cached and time.monotonic() - cached[0] < SNAPSHOT_TTL:
                return cached[1]
            try:
                image = await self._client.get_latest_event_image(camera_id)
            except (
                BoschCameraAuthError,
                BoschCameraConnectionError,
                BoschCameraInvalidResponseError,
            ) as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="snapshot_failed"
                ) from err
            self._snapshots[camera_id] = (time.monotonic(), image)
            return image

    async def _async_read_light(self, camera: Camera) -> LightState | LightingSwitch:
        """Read the lights of an outdoor camera."""
        if camera.model is CameraModel.EYES_OUTDOOR_II:
            return await self._client.get_lighting_switch(camera.id)
        return await get_light_state(
            async_get_clientsession(self.hass),
            await self._async_get_token(),
            camera.id,
        )

    async def _async_update_light_states(self, cameras: list[Camera]) -> None:
        """Poll the lights of each outdoor camera, isolating failures."""
        # Forget removed cameras so a camera that comes back is logged again.
        listed = {camera.id for camera in cameras}
        self._light_unreachable &= listed
        for camera_id in self._light_writes.keys() - listed:
            del self._light_writes[camera_id]
            self._light_groups_written.pop(camera_id, None)
        polled: dict[str, tuple[int, LightState | LightingSwitch | None]] = {}
        for camera in cameras:
            if camera.model not in (
                CameraModel.EYES_OUTDOOR,
                CameraModel.EYES_OUTDOOR_II,
            ):
                continue
            writes = self._light_writes[camera.id]
            self._light_groups_written.pop(camera.id, None)
            state: LightState | LightingSwitch | None
            try:
                state = await self._async_read_light(camera)
            except BoschCameraAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from err
            except BoschCameraConnectionError, BoschCameraInvalidResponseError:
                if camera.id not in self._light_unreachable:
                    self._light_unreachable.add(camera.id)
                    _LOGGER.info("The light of %s is unreachable", camera.title)
                _LOGGER.debug("Unable to read the light of a camera", exc_info=True)
                state = None
            else:
                if camera.id in self._light_unreachable:
                    self._light_unreachable.discard(camera.id)
                    _LOGGER.info("The light of %s is reachable again", camera.title)
            polled[camera.id] = (writes, state)
        # A write that finished while polling makes the polled state outdated,
        # also for cameras polled before the write.
        states: dict[str, LightState] = {}
        switches: dict[str, LightingSwitch] = {}
        for camera_id, (writes, state) in polled.items():
            if writes != self._light_writes[camera_id]:
                cached = self.light_states.get(camera_id) or self.lighting_switches.get(
                    camera_id
                )
                if isinstance(state, LightingSwitch) and isinstance(
                    cached, LightingSwitch
                ):
                    # Keep the polled value of every group that was not written.
                    state = replace(
                        state,
                        **{
                            group: getattr(cached, group)
                            for group in self._light_groups_written[camera_id]
                        },
                    )
                else:
                    state = cached
            if isinstance(state, LightingSwitch):
                switches[camera_id] = state
            elif state is not None:
                states[camera_id] = state
        self.light_states = states
        self.lighting_switches = switches

    async def async_set_light(self, camera_id: str, on: bool) -> None:
        """Switch the light of a camera and remember the new state."""
        known = self.light_states.get(camera_id)
        intensity = known.front_light_intensity if known else None
        try:
            result = await cloud_set_camera_light(
                async_get_clientsession(self.hass),
                await self._async_get_token(),
                camera_id,
                on,
                gen2=False,
                last_front_intensity=intensity or 1.0,
            )
        except BoschCameraAuthError as err:
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except BoschCameraConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="light_failed"
            ) from err
        if result.status in (401, 403):
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            )
        if not result.ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="light_failed"
            )
        self._light_writes[camera_id] += 1
        self.light_states[camera_id] = LightState(
            front_light_on=on,
            wallwasher_on=on,
            front_light_intensity=intensity,
        )
        self.async_update_listeners()

    def _written_state(self, camera_id: str) -> CameraAccountStates | None:
        """Return the state to apply a write to, None if the camera was removed."""
        if (state := self.account_states.get(camera_id)) is not None:
            return state
        # A poll may omit the state of a camera that is still listed.
        if camera_id in self.data:
            return CameraAccountStates(None, None)
        return None

    async def _async_update_audio_settings(self, cameras: list[Camera]) -> None:
        """Poll the audio settings of each camera, isolating failures."""
        # Forget removed cameras so a camera that comes back is logged again.
        listed = {camera.id for camera in cameras}
        self._audio_unreachable &= listed
        for camera_id in self._audio_writes.keys() - listed:
            del self._audio_writes[camera_id]
        polled: dict[str, tuple[int, AudioSettings | None]] = {}
        for camera in cameras:
            writes = self._audio_writes[camera.id]
            try:
                settings = await self._client.get_audio_settings(camera.id)
            except BoschCameraAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from err
            except BoschCameraConnectionError, BoschCameraInvalidResponseError:
                if camera.id not in self._audio_unreachable:
                    self._audio_unreachable.add(camera.id)
                    _LOGGER.info(
                        "The audio settings of %s are unreachable", camera.title
                    )
                _LOGGER.debug("Unable to read the audio settings", exc_info=True)
                settings = None
            else:
                if camera.id in self._audio_unreachable:
                    self._audio_unreachable.discard(camera.id)
                    _LOGGER.info(
                        "The audio settings of %s are reachable again", camera.title
                    )
            polled[camera.id] = (writes, settings)
        # A write that finished while polling makes the polled state outdated,
        # also for cameras polled before the write.
        current: dict[str, AudioSettings] = {}
        for camera_id, (writes, settings) in polled.items():
            if writes != self._audio_writes[camera_id]:
                settings = self.audio_settings.get(camera_id)
            if settings is not None:
                current[camera_id] = settings
        self.audio_settings = current

    async def async_set_speaker_level(self, camera_id: str, level: int) -> None:
        """Set the speaker level of a camera and update the cached settings."""
        try:
            await self._client.set_audio_settings(camera_id, speaker_level=level)
        except BoschCameraAuthError as err:
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except (BoschCameraConnectionError, BoschCameraInvalidResponseError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="speaker_level_failed"
            ) from err
        # The camera may have been removed while the write was running.
        if camera_id not in self.data:
            return
        self._audio_writes[camera_id] += 1
        known = self.audio_settings.get(camera_id) or AudioSettings(
            None, None, None, {}
        )
        self.audio_settings[camera_id] = replace(known, speaker_level=level)
        self.async_update_listeners()

    async def async_set_light_brightness(
        self, camera_id: str, group: str, brightness: int
    ) -> None:
        """Set the brightness of one light group of a Gen2 camera, 0 is off."""
        switch = self.lighting_switches[camera_id]
        change: dict[str, Any] = {
            group: _with_brightness(getattr(switch, group), brightness)
        }
        try:
            # Switching a group on only toggles it, so the brightness goes first.
            await self._client.set_lighting_switch(camera_id, **change)
            self._record_light_write(camera_id, switch, group, change)
            # Re-read after the await: a poll may have changed the peer group.
            latest = self.lighting_switches[camera_id]
            if group == "front":
                toggle, enabled = LightSwitchGroup.FRONT, brightness > 0
            else:
                other = latest.bottom_led if group == "top_led" else latest.top_led
                toggle, enabled = (
                    LightSwitchGroup.TOPDOWN,
                    bool(brightness or other.brightness),
                )
            await self._client.set_light_switch_enabled(camera_id, toggle, enabled)
            # A poll failing during the toggle may have cleared the cached state.
            self._record_light_write(camera_id, latest, group, change)
        except BoschCameraAuthError as err:
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except (BoschCameraConnectionError, BoschCameraInvalidResponseError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="light_failed"
            ) from err

    def _record_light_write(
        self,
        camera_id: str,
        switch: LightingSwitch,
        group: str,
        change: dict[str, Any],
    ) -> None:
        """Cache a brightness write that the camera accepted."""
        self._light_writes[camera_id] += 1
        self._light_groups_written[camera_id].add(group)
        latest = self.lighting_switches.get(camera_id, switch)
        self.lighting_switches[camera_id] = replace(latest, **change)
        self.async_update_listeners()

    async def async_set_privacy_mode(self, camera_id: str, enabled: bool) -> None:
        """Switch the privacy mode of a camera and update the cached state."""
        result = await self._client.set_privacy_mode(camera_id, enabled)
        if result.status in (401, 403):
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            )
        if not result.ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="privacy_mode_failed"
            )
        if (state := self._written_state(camera_id)) is None:
            return
        # The camera list is only polled every few minutes.
        self._write_seq += 1
        self._written_at[camera_id, "privacy_mode"] = self._write_seq
        self.account_states[camera_id] = replace(state, privacy_mode=enabled)
        self.async_update_listeners()

    async def async_restart_camera(self, camera_id: str) -> None:
        """Restart a camera through the Bosch cloud."""
        token = await self.async_get_access_token()
        try:
            result = await soft_reset(
                async_get_clientsession(self.hass), token, camera_id
            )
        except BoschCameraAuthError as err:
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except BoschCameraConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_failed"
            ) from err
        if not result.ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_failed"
            )

    async def async_set_notifications(self, camera_id: str, enabled: bool) -> None:
        """Switch the push notifications of a camera and update the cached state."""
        result = await self._client.set_notifications(camera_id, enabled)
        if result.status in (401, 403):
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            )
        if not result.ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="notifications_failed"
            )
        if (state := self._written_state(camera_id)) is None:
            return
        # The camera list is only polled every few minutes.
        self._write_seq += 1
        self._written_at[camera_id, "notifications_status"] = self._write_seq
        self.account_states[camera_id] = replace(
            state,
            notifications_status="FOLLOW_CAMERA_SCHEDULE" if enabled else "ALWAYS_OFF",
        )
        self.async_update_listeners()

    async def async_set_motion_detection(self, camera_id: str, enabled: bool) -> None:
        """Switch the motion detection of a camera and update the cached state."""
        try:
            await self._client.set_motion_enabled(camera_id, enabled)
        except BoschCameraAuthError as err:
            self.config_entry.async_start_reauth_if_available(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except (BoschCameraConnectionError, BoschCameraInvalidResponseError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="motion_detection_failed"
            ) from err
        # The camera may have been removed while the write was running.
        if camera_id not in self.data:
            return
        # The camera may revert the write within a second, so the next poll wins.
        self._motion_writes[camera_id] += 1
        self.motion_states[camera_id] = enabled
        self.async_update_listeners()

    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        await self._oauth_session.async_ensure_token_valid()
        return str(self._oauth_session.token[CONF_ACCESS_TOKEN])

    def _sync_devices(self, cameras: dict[str, Camera]) -> None:
        """Remove devices of cameras no longer in the account, refresh the rest."""
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            camera = next(
                (
                    cameras[camera_id]
                    for domain, camera_id in device.identifiers
                    if domain == DOMAIN and camera_id in cameras
                ),
                None,
            )
            if camera is None:
                device_registry.async_remove_device(device.id)
            elif (
                device.name != camera.title
                or device.sw_version != camera.firmware_version
            ):
                device_registry.async_update_device(
                    device.id, name=camera.title, sw_version=camera.firmware_version
                )


class BoschWifiCoordinator(DataUpdateCoordinator[dict[str, int | None]]):
    """Fetch the Wi-Fi signal strength of every camera."""

    config_entry: BoschCameraConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BoschCameraConfigEntry,
        cameras: BoschCameraCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_wifi",
            update_interval=WIFI_SCAN_INTERVAL,
        )
        self._cameras = cameras
        self._unreachable: set[str] = set()
        config_entry.async_on_unload(
            cameras.async_add_listener(self._forget_removed_cameras)
        )

    @callback
    def _forget_removed_cameras(self) -> None:
        """Forget the failures of cameras that left the list."""
        self._unreachable &= set(self._cameras.data)

    @override
    async def _async_update_data(self) -> dict[str, int | None]:
        """Fetch the signal strength of each camera."""
        token = await self._cameras.async_get_access_token()
        session = async_get_clientsession(self.hass)
        data: dict[str, int | None] = {}
        # The first poll runs before any entity exists; later ones only fetch
        # cameras that have an enabled sensor.
        subscribed = set(self.async_contexts())
        cameras = self._cameras.data
        camera_ids = [
            camera_id
            for camera_id in cameras
            if self.data is None or camera_id in subscribed
        ]
        for camera_id in camera_ids:
            try:
                info = await get_wifi_info(session, token, camera_id)
            except BoschCameraAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from err
            except BoschCameraConnectionError, BoschCameraInvalidResponseError:
                # One failing camera must not hide the others; it stays unavailable.
                # The camera can leave the list while the request is pending.
                if camera_id not in self._cameras.data:
                    continue
                if camera_id not in self._unreachable:
                    self._unreachable.add(camera_id)
                    _LOGGER.info(
                        "The Wi-Fi signal of %s is unreachable",
                        cameras[camera_id].title,
                    )
                _LOGGER.debug("Unable to read the Wi-Fi info", exc_info=True)
                continue
            if camera_id in self._unreachable:
                self._unreachable.discard(camera_id)
                _LOGGER.info(
                    "The Wi-Fi signal of %s is reachable again",
                    cameras[camera_id].title,
                )
            data[camera_id] = info.signal_strength
        return data


class BoschFirmwareCoordinator(DataUpdateCoordinator[dict[str, FirmwareStatus]]):
    """Fetch the firmware status of every camera of the account."""

    config_entry: BoschCameraConfigEntry
    cameras: BoschCameraCoordinator

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BoschCameraConfigEntry,
        cameras: BoschCameraCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} firmware",
            update_interval=FIRMWARE_SCAN_INTERVAL,
        )
        self.cameras = cameras
        self._unavailable: set[str] = set()
        # Entities are added even when the first refresh fails.
        self.data = {}

    @override
    async def _async_update_data(self) -> dict[str, FirmwareStatus]:
        """Fetch the firmware status of the known cameras."""
        session = async_get_clientsession(self.hass)
        token = await self.cameras.async_get_access_token()
        statuses: dict[str, FirmwareStatus] = {}
        for camera_id in self.cameras.data:
            try:
                statuses[camera_id] = await get_firmware_status(
                    session, token, camera_id
                )
                if camera_id in self._unavailable:
                    self._unavailable.discard(camera_id)
                    _LOGGER.info("Firmware status of %s is back", camera_id)
            except BoschCameraAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from err
            except BoschCameraConnectionError, BoschCameraInvalidResponseError:
                # Only this camera's entity goes unavailable.
                if camera_id not in self._unavailable:
                    self._unavailable.add(camera_id)
                    _LOGGER.info("Firmware status of %s is unavailable", camera_id)
        return statuses


def _with_brightness(group: LightGroup, brightness: int) -> LightGroup:
    """Return the group with a new brightness, keeping its color or white."""
    if group.color is not None:
        return LightGroup(brightness, group.color)
    # The camera ignores a white balance sent with brightness 0, so it may be unset.
    white = (
        DEFAULT_WHITE_BALANCE if group.white_balance is None else group.white_balance
    )
    return LightGroup(brightness, white_balance=min(1.0, max(-1.0, white)))
