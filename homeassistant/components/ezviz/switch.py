"""Support for EZVIZ Switch sensors."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from threading import Lock
from typing import Any, override

from pyezvizapi import (
    HcNetSdkLanEndpoint,
    HcNetSdkPurePythonClient,
    ezviz_lan_services_switch_succeeded,
)
from pyezvizapi.constants import DeviceSwitchType, SupportExt
from pyezvizapi.exceptions import HTTPError, PyEzvizError

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DEFAULT_CAMERA_USERNAME, DOMAIN
from .coordinator import EzvizConfigEntry, EzvizDataUpdateCoordinator
from .entity import EzvizBaseEntity, EzvizEntity

# Only applies to the local RTSP switch, which polls the camera over the LAN.
# The other switches are coordinator entities and do not poll.
SCAN_INTERVAL = timedelta(minutes=5)
# A camera restarts its local services for up to ~40 s after a services write.
LOCAL_RTSP_WRITE_SETTLE = timedelta(seconds=60)
PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class EzvizSwitchEntityDescription(SwitchEntityDescription):
    """Describe a EZVIZ switch."""

    supported_ext: str | None


SWITCH_TYPES: dict[int, EzvizSwitchEntityDescription] = {
    3: EzvizSwitchEntityDescription(
        key="3",
        translation_key="status_light",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=None,
    ),
    7: EzvizSwitchEntityDescription(
        key="7",
        translation_key="privacy",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportPtzPrivacy.value),
    ),
    10: EzvizSwitchEntityDescription(
        key="10",
        translation_key="infrared_light",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportCloseInfraredLight.value),
    ),
    21: EzvizSwitchEntityDescription(
        key="21",
        translation_key="sleep",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportSleep.value),
    ),
    22: EzvizSwitchEntityDescription(
        key="22",
        translation_key="audio",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportAudioOnoff.value),
    ),
    25: EzvizSwitchEntityDescription(
        key="25",
        translation_key="motion_tracking",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportIntelligentTrack.value),
    ),
    29: EzvizSwitchEntityDescription(
        key="29",
        translation_key="all_day_video_recording",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportFullDayRecord.value),
    ),
    32: EzvizSwitchEntityDescription(
        key="32",
        translation_key="auto_sleep",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportAutoSleep.value),
    ),
    301: EzvizSwitchEntityDescription(
        key="301",
        translation_key="flicker_light_on_movement",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportActiveDefense.value),
    ),
    305: EzvizSwitchEntityDescription(
        key="305",
        translation_key="pir_motion_activated_light",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportLightRelate.value),
    ),
    306: EzvizSwitchEntityDescription(
        key="306",
        translation_key="tamper_alarm",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportTamperAlarm.value),
    ),
    650: EzvizSwitchEntityDescription(
        key="650",
        translation_key="follow_movement",
        device_class=SwitchDeviceClass.SWITCH,
        supported_ext=str(SupportExt.SupportTracking.value),
    ),
}


LOCAL_RTSP_SWITCH = SwitchEntityDescription(
    key="local_rtsp",
    translation_key="local_rtsp",
    device_class=SwitchDeviceClass.SWITCH,
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EzvizConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up EZVIZ switch based on a config entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        EzvizSwitch(coordinator, camera, switch_number)
        for camera in coordinator.data
        for switch_number in coordinator.data[camera]["switches"]
        if switch_number in SWITCH_TYPES
        if SWITCH_TYPES[switch_number].supported_ext
        in coordinator.data[camera]["supportExt"]
        or SWITCH_TYPES[switch_number].supported_ext is None
    )

    # The local RTSP service is switched over the camera's LAN command port,
    # which needs the per-camera credentials stored in the camera config entry.
    camera_entries = {
        item.unique_id: item
        for item in hass.config_entries.async_entries(DOMAIN)
        if item.source != SOURCE_IGNORE and CONF_PASSWORD in item.data
    }
    async_add_entities(
        (
            EzvizLocalRtspSwitch(
                coordinator,
                camera,
                camera_entries[camera].data.get(CONF_USERNAME, DEFAULT_CAMERA_USERNAME),
                camera_entries[camera].data[CONF_PASSWORD],
            )
            for camera in coordinator.data
            if camera in camera_entries
        ),
        update_before_add=True,
    )


class EzvizSwitch(EzvizEntity, SwitchEntity):
    """Representation of a EZVIZ sensor."""

    def __init__(
        self, coordinator: EzvizDataUpdateCoordinator, serial: str, switch_number: int
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, serial)
        self._switch_number = switch_number
        self._attr_unique_id = (
            f"{serial}_{self._camera_name}.{DeviceSwitchType(switch_number).name}"
        )
        self.entity_description = SWITCH_TYPES[switch_number]
        self._attr_is_on = self.data["switches"][switch_number]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Change a device switch on the camera."""
        try:
            if await self.hass.async_add_executor_job(
                self.coordinator.ezviz_client.switch_status,
                self._serial,
                self._switch_number,
                1,
            ):
                self._attr_is_on = True
                self.async_write_ha_state()

        except (HTTPError, PyEzvizError) as err:
            raise HomeAssistantError(f"Failed to turn on switch {self.name}") from err

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Change a device switch on the camera."""
        try:
            if await self.hass.async_add_executor_job(
                self.coordinator.ezviz_client.switch_status,
                self._serial,
                self._switch_number,
                0,
            ):
                self._attr_is_on = False
                self.async_write_ha_state()

        except (HTTPError, PyEzvizError) as err:
            raise HomeAssistantError(f"Failed to turn off switch {self.name}") from err

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._attr_is_on = self.data["switches"].get(self._switch_number)
        super()._handle_coordinator_update()


class EzvizLocalRtspSwitch(EzvizBaseEntity, SwitchEntity):
    """Local RTSP service of an EZVIZ camera.

    Some cameras turn their RTSP service off after a power cut; the EZVIZ app
    turns it back on through the camera's local command port.
    """

    entity_description = LOCAL_RTSP_SWITCH

    def __init__(
        self,
        coordinator: EzvizDataUpdateCoordinator,
        serial: str,
        username: str,
        password: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, serial)
        self._attr_unique_id = f"{serial}_{LOCAL_RTSP_SWITCH.key}"
        self._username = username
        self._password = password
        self._lan_reachable = True
        self._written_at: datetime | None = None
        # Polls and writes run in executor threads; serialize them so a poll
        # that read the old state cannot overwrite a newer write.
        self._lock = Lock()

    @property
    @override
    def available(self) -> bool:
        """Return True if the camera answers on its local command port."""
        return super().available and self._lan_reachable

    def _client(self) -> HcNetSdkPurePythonClient:
        """Return a client for the camera's local command port."""
        host = self.data.get("local_ip")
        if host in (None, "", "0.0.0.0"):
            raise OSError("local IP address unknown")
        return HcNetSdkPurePythonClient(
            HcNetSdkLanEndpoint(serial=self._serial, host=host),
            self._password,
            username=self._username,
        )

    def update(self) -> None:
        """Read the RTSP service state from the camera."""
        with self._lock:
            self._update()

    def _update(self) -> None:
        try:
            state = self._client().services_switch_state()
        except (OSError, PyEzvizError) as err:
            if (
                self._written_at is not None
                and dt_util.utcnow() - self._written_at < LOCAL_RTSP_WRITE_SETTLE
            ):
                return
            if self._lan_reachable:
                _LOGGER.info("Camera %s is unreachable locally: %s", self._serial, err)
            self._lan_reachable = False
            return

        if not self._lan_reachable:
            _LOGGER.info("Camera %s is reachable locally again", self._serial)
        self._lan_reachable = True
        self._attr_is_on = None if state.rtsp is None else state.rtsp == 1

    def _set_rtsp(self, enabled: bool) -> None:
        """Write the RTSP service state, keeping the other local services."""
        with self._lock:
            self._write_rtsp(enabled)

    def _write_rtsp(self, enabled: bool) -> None:
        try:
            client = self._client()
            current = client.services_switch_state()
            result = client.services_switch_set(
                current_payload=current.raw, rtsp=int(enabled)
            )
            # result.succeeded only means that the camera sent a reply
            accepted = result.succeeded and ezviz_lan_services_switch_succeeded(
                result.output
            )
        except (OSError, PyEzvizError) as err:
            raise HomeAssistantError(
                f"Failed to change local RTSP of {self._camera_name}"
            ) from err

        if not accepted:
            raise HomeAssistantError(
                f"Camera {self._camera_name} rejected the local RTSP change"
            )
        self._attr_is_on = enabled
        self._written_at = dt_util.utcnow()

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the local RTSP service on."""
        self._set_rtsp(True)

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the local RTSP service off."""
        self._set_rtsp(False)
