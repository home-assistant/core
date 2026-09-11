"""Support for the Netatmo cameras."""

import logging
from typing import TYPE_CHECKING, Any, cast, override

import aiohttp
from pyatmo import ApiError as NetatmoApiError, modules as NaModules
from pyatmo.event import Event as NaEvent

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_EVENT_TYPE,
    CAMERA_TRIGGERS,
    CONF_URL_SECURITY,
    DOMAIN,
    EVENT_TYPE_CONNECTION,
    EVENT_TYPE_DISCONNECTION,
    EVENT_TYPE_LIGHT_MODE,
    EVENT_TYPE_OFF,
    EVENT_TYPE_ON,
    MANUFACTURER,
    NETATMO_ALIM_STATUS_ONLINE,
    NETATMO_CREATE_CAMERA,
    WEBHOOK_PUSH_TYPE,
    NetatmoServiceArgument,
)
from .coordinator import EVENT, HOME, SIGNAL_NAME, NetatmoConfigEntry, NetatmoDevice
from .entity import NetatmoModuleEntity
from .helper import device_type_to_str

if TYPE_CHECKING:
    from homeassistant.components.stream import Stream

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

DEFAULT_QUALITY = "high"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NetatmoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Netatmo camera platform."""

    @callback
    def _create_entity(netatmo_device: NetatmoDevice) -> None:
        entity = NetatmoCamera(netatmo_device)
        async_add_entities([entity])

    entry.async_on_unload(
        async_dispatcher_connect(hass, NETATMO_CREATE_CAMERA, _create_entity)
    )


class NetatmoCamera(NetatmoModuleEntity, Camera):
    """Representation of a Netatmo camera."""

    _attr_brand = MANUFACTURER
    _attr_configuration_url = CONF_URL_SECURITY
    device: NaModules.Camera
    _quality = DEFAULT_QUALITY
    _monitoring: bool | None = None
    _attr_name = None

    def __init__(
        self,
        netatmo_device: NetatmoDevice,
    ) -> None:
        """Set up for access to the Netatmo camera images."""
        Camera.__init__(self)
        super().__init__(netatmo_device)
        # Custom attribute to indicate pending webhook connection/monitoring status,
        # None means no mid-poll webhook, True means positive webhook, False means negative webhook.
        self._webhook_connection: bool | None = None
        self._webhook_on: bool | None = None

        self._attr_unique_id = (
            f"{netatmo_device.device.entity_id}-{device_type_to_str(self.device_type)}"
        )
        self._light_state = None
        self._vpn_url = self.device.vpn_url

        self._publishers.extend(
            [
                {
                    "name": HOME,
                    "home_id": self.home.entity_id,
                    SIGNAL_NAME: f"{HOME}-{self.home.entity_id}",
                },
                {
                    "name": EVENT,
                    "home_id": self.home.entity_id,
                    SIGNAL_NAME: f"{EVENT}-{self.home.entity_id}",
                },
            ]
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Entity created."""
        await super().async_added_to_hass()

        for event_type in CAMERA_TRIGGERS:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"signal-{DOMAIN}-webhook-{event_type}",
                    self.handle_event,
                )
            )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"signal-{DOMAIN}-update-HOME",
                self.async_update_status_callback,
            )
        )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"signal-{DOMAIN}-update-EVENT",
                self.async_update_callback,
            )
        )
        self.data_handler.cameras[self.device.entity_id] = self.device.name

    @callback
    def handle_event(self, event: dict) -> None:
        """Handle webhook events."""
        data = event["data"]
        event_type = data.get(ATTR_EVENT_TYPE)
        push_type = data.get(WEBHOOK_PUSH_TYPE)

        if not push_type:
            _LOGGER.debug("Event has no push_type, returning")
            return

        if not data.get("camera_id"):
            _LOGGER.debug("Event %s has no camera ID, returning", event_type)
            return

        if (
            data["home_id"] == self.home.entity_id
            and data["camera_id"] == self.device.entity_id
        ):
            # device_type to be stripped "DeviceType."
            device_push_type = f"{self.device_type.name}-{event_type}"
            if push_type != device_push_type:
                _LOGGER.debug(
                    "Event push_type %s does not match device push_type %s, returning",
                    push_type,
                    device_push_type,
                )
                return

            if event_type == EVENT_TYPE_DISCONNECTION:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning off and marking as unavailable",
                    data["camera_id"],
                    event_type,
                )
                self._webhook_connection = False
                self._attr_motion_detection_enabled = False
            elif event_type == EVENT_TYPE_OFF:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning monitoring off",
                    data["camera_id"],
                    event_type,
                )
                self._webhook_on = False
                self._attr_motion_detection_enabled = False
            elif event_type == EVENT_TYPE_CONNECTION:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning on and marking as available",
                    data["camera_id"],
                    event_type,
                )
                self._webhook_connection = True
                if self.device_type != "NDB":
                    self._webhook_on = False
                self._attr_motion_detection_enabled = False
            elif event_type == EVENT_TYPE_ON:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning monitoring on",
                    data["camera_id"],
                    event_type,
                )
                self._webhook_on = True
                if self.device_type != "NDB":
                    self._attr_motion_detection_enabled = True
            elif event_type == EVENT_TYPE_LIGHT_MODE:
                if data.get("sub_type"):
                    self._light_state = data["sub_type"]
                else:
                    _LOGGER.debug(
                        "Camera %s has received light mode event without sub_type",
                        data["camera_id"],
                    )
            else:
                _LOGGER.debug(
                    "Camera %s has received unexpected event as type %s",
                    data["camera_id"],
                    event_type,
                )

            self.async_write_ha_state()
            return

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""

        # Return None when the camera cannot provide a live snapshot,
        # to prevent unnecessary API calls and errors in the logs
        if not self.available or not self.is_on:
            return None
        try:
            return cast(bytes, await self.device.async_get_live_snapshot())
        except (
            aiohttp.ClientPayloadError,
            aiohttp.ContentTypeError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientConnectorError,
            NetatmoApiError,
        ) as err:
            _LOGGER.debug("Could not fetch live camera image (%s)", err)
        return None

    @property
    @override
    def is_on(self) -> bool:
        """Return whether monitoring is currently active."""
        # Webhook override
        if self._webhook_on is not None:
            if self._webhook_on and self.device_type == "NDB":
                return self.device.alim_status == NETATMO_ALIM_STATUS_ONLINE
            return self._webhook_on

        # Fallback to pyatmo property
        if self.device_type == "NDB":
            return self.device.alim_status == NETATMO_ALIM_STATUS_ONLINE
        return (
            bool(self.device.monitoring)
            and self.device.alim_status == NETATMO_ALIM_STATUS_ONLINE
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        # Webhook override
        if self._webhook_connection is not None:
            return self._webhook_connection and super().available

        # Fallback to pyatmo property
        return super().available and bool(
            getattr(self.device, "alim_status", None) == NETATMO_ALIM_STATUS_ONLINE
        )

    @property
    @override
    def supported_features(self) -> CameraEntityFeature:
        """Return supported features."""
        supported_features = CameraEntityFeature.ON_OFF
        if self.device_type != "NDB":
            supported_features |= CameraEntityFeature.STREAM
        return supported_features

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        return {
            "id": self.device.entity_id,
            "monitoring": self.is_on,
            "sd_status": self.device.sd_status,
            "alim_status": self.device.alim_status,
            "is_local": self.device.is_local,
            "vpn_url": self.device.vpn_url,
            "local_url": self.device.local_url,
            "light_state": self._light_state,
        }

    @override
    async def async_turn_off(self) -> None:
        """Turn off camera."""
        # Return early if camera is already off or unavailable (None).
        if self.is_on is not True:
            return
        try:
            await self.device.async_monitoring_off()
            # Clear transient monitoring webhook flag to reflect the actual state from the device.
            self._webhook_on = None
        except (
            aiohttp.ClientPayloadError,
            aiohttp.ContentTypeError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientConnectorError,
            NetatmoApiError,
        ) as err:
            raise HomeAssistantError(f"Could not turn off camera: {err}") from err

    @override
    async def async_turn_on(self) -> None:
        """Turn on camera."""
        # Return early if camera is already on or unavailable (None).
        if self.is_on is not False:
            return
        try:
            await self.device.async_monitoring_on()
            # Clear transient monitoring webhook flag to reflect the actual state from the device.
            self._webhook_on = None
        except (
            aiohttp.ClientPayloadError,
            aiohttp.ContentTypeError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientConnectorError,
            NetatmoApiError,
        ) as err:
            raise HomeAssistantError(f"Could not turn on camera: {err}") from err

    @override
    async def stream_source(self) -> str | None:
        """Return the stream source."""
        # Return None when the camera cannot provide a live stream.
        if not self.is_on or not self.available:
            return None

        if self.device.is_local:
            await self.device.async_update_camera_urls()

        if self.device.local_url:
            return f"{self.device.local_url}/live/files/{self._quality}/index.m3u8"
        return f"{self.device.vpn_url}/live/files/{self._quality}/index.m3u8"

    @callback
    @override
    def async_update_callback(self) -> None:
        """Update the entity's state."""

        if self.device_type == "NDB":
            self._attr_motion_detection_enabled = False
        # Other cameras have motion detection when monitoring.
        else:
            self._attr_motion_detection_enabled = self.is_on

        self.data_handler.events[self.device.entity_id] = self.process_events(
            self.device.events
        )

        # The vpn_url expires, so move a running stream to the new one
        if self.device.vpn_url != self._vpn_url:
            self._vpn_url = self.device.vpn_url
            if (stream := self.stream) is not None:
                self.hass.async_create_task(self._async_update_stream_source(stream))

        self.async_write_ha_state()

    async def _async_update_stream_source(self, stream: Stream) -> None:
        """Move the stream to the current camera URL."""
        if (source := await self.stream_source()) != stream.source:
            stream.update_source(source)

        self.async_write_ha_state()

    @callback
    def async_update_status_callback(self) -> None:
        """Update state after a full HOME status refresh."""
        # Clear the webhook flags as polling has updated the state,
        # and we want to reflect the actual state from the device.
        self._webhook_connection = None
        self._webhook_on = None
        self.async_update_callback()

    def process_events(self, event_list: list[NaEvent]) -> dict:
        """Add meta data to events."""
        events = {}
        for event in event_list:
            if not (video_id := event.video_id):
                continue
            event_data = event.__dict__
            event_data["subevents"] = [
                event.__dict__
                for event in event_data.get("subevents", [])
                if not isinstance(event, dict)
            ]
            event_data["media_url"] = self.get_video_url(video_id)
            events[event.event_time] = event_data
        return events

    def get_video_url(self, video_id: str) -> str:
        """Get video url."""
        if self.device.is_local:
            return (
                f"{self.device.local_url}/vod/{video_id}"
                f"/files/{self._quality}/index.m3u8"
            )
        return f"{self.device.vpn_url}/vod/{video_id}/files/{self._quality}/index.m3u8"

    def fetch_person_ids(self, persons: list[str | None]) -> list[str]:
        """Fetch matching person ids for given list of persons."""
        person_ids = []
        person_id_errors = []

        for person in persons:
            person_id = None
            for pid, data in self.home.persons.items():
                if data.pseudo == person:
                    person_ids.append(pid)
                    person_id = pid
                    break

            if person_id is None:
                person_id_errors.append(person)

        if person_id_errors:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="persons_not_registered",
                translation_placeholders={
                    "persons": ", ".join(map(str, person_id_errors))
                },
            )

        return person_ids

    async def _service_set_persons_home(self, **kwargs: Any) -> None:
        """Service to change current home schedule."""
        persons = kwargs.get(NetatmoServiceArgument.PERSONS, [])
        person_ids = self.fetch_person_ids(persons)

        await self.home.async_set_persons_home(person_ids=person_ids)
        _LOGGER.debug("Set %s as at home", persons)

    async def _service_set_person_away(self, **kwargs: Any) -> None:
        """Service to mark a person as away or set the home as empty."""
        person = kwargs.get(NetatmoServiceArgument.PERSON)
        person_ids = self.fetch_person_ids([person] if person else [])
        person_id = next(iter(person_ids), None)

        await self.home.async_set_persons_away(
            person_id=person_id,
        )

        if person_id:
            _LOGGER.debug("Set %s as away %s", person, person_id)
        else:
            _LOGGER.debug("Set home as empty")

    async def _service_set_camera_light(self, **kwargs: Any) -> None:
        """Service to set light mode."""
        if not isinstance(self.device, NaModules.netatmo.NOC):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_floodlight",
                translation_placeholders={
                    "device_type": self.device_type,
                    "device_name": self.device.name,
                },
            )

        mode = str(kwargs.get(NetatmoServiceArgument.CAMERA_LIGHT_MODE))
        _LOGGER.debug("Turn %s camera light for '%s'", mode, self._attr_name)
        await self.device.async_set_floodlight_state(mode)
