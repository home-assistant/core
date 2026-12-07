"""Support for the Netatmo cameras."""

import asyncio
import logging
from typing import TYPE_CHECKING, Any, cast, override

import aiohttp
from pyatmo import ApiError as NetatmoApiError, modules as NaModules
from pyatmo.event import Event as NaEvent

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_EVENT_TYPE,
    CAMERA_TRIGGERS,
    CONF_URL_SECURITY,
    DOMAIN,
    DOORBELL_TRIGGERS,
    EVENT_TYPE_CONNECTION,
    EVENT_TYPE_DISCONNECTION,
    EVENT_TYPE_LIGHT_MODE,
    EVENT_TYPE_OFF,
    EVENT_TYPE_ON,
    MANUFACTURER,
    NETATMO_ALIM_STATUS_ONLINE,
    NETATMO_CREATE_CAMERA,
    NETATMO_DOORBELLS,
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

CAMERA_ERRORS = (
    aiohttp.ClientPayloadError,
    aiohttp.ContentTypeError,
    aiohttp.ServerDisconnectedError,
    aiohttp.ClientConnectorError,
    NetatmoApiError,
    TimeoutError,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NetatmoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Netatmo camera platform."""

    @callback
    def _create_entity(netatmo_device: NetatmoDevice) -> None:
        """Create a Netatmo camera entity."""

        entity: NetatmoCamera | NetatmoDoorbell

        if netatmo_device.device.device_type in NETATMO_DOORBELLS:
            entity = NetatmoDoorbell(netatmo_device)
        else:
            entity = NetatmoCamera(netatmo_device)
        async_add_entities([entity])

    entry.async_on_unload(
        async_dispatcher_connect(hass, NETATMO_CREATE_CAMERA, _create_entity)
    )


class NetatmoBaseCamera(NetatmoModuleEntity, Camera):
    """Representation of a Netatmo base camera."""

    _attr_brand = MANUFACTURER
    _attr_configuration_url = CONF_URL_SECURITY
    device: NaModules.Camera
    _quality = DEFAULT_QUALITY
    _attr_name = None
    _override_connection: bool | None = None
    _monitoring: bool = True

    def __init__(
        self,
        netatmo_device: NetatmoDevice,
    ) -> None:
        """Set up for access to the Netatmo camera images."""
        Camera.__init__(self)
        super().__init__(netatmo_device)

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
                    "update_callback": self.async_home_update_callback,
                },
                {
                    "name": EVENT,
                    "home_id": self.home.entity_id,
                    SIGNAL_NAME: f"{EVENT}-{self.home.entity_id}",
                    "update_callback": self.async_event_update_callback,
                },
            ]
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Entity created."""
        await super().async_added_to_hass()
        signal_event = f"{EVENT}-{self.device.home.entity_id}"
        await self.data_handler.subscribe(
            EVENT, signal_event, None, home_id=self.device.home.entity_id
        )

        self.async_event_update_callback()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Entity removed."""
        await super().async_will_remove_from_hass()
        signal_event = f"{EVENT}-{self.device.home.entity_id}"
        await self.data_handler.unsubscribe(signal_event, None)

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        if not self.is_on:
            _LOGGER.debug(
                "Camera %s is offline, cannot fetch live image", self.device.entity_id
            )
            return None

        try:
            return cast(bytes, await self.device.async_get_live_snapshot())
        except CAMERA_ERRORS as err:
            _LOGGER.debug("Could not fetch live camera image (%s)", err)
        return None

    @override
    async def async_create_stream(self) -> Stream | None:
        """Return a stream response from the camera."""
        if not self.is_on:
            _LOGGER.debug(
                "Camera %s is offline, cannot fetch stream", self.device.entity_id
            )
            return None
        return await super().async_create_stream()

    @property
    def _is_power_ok(self) -> bool:
        """Return true if power allows camera to monitor."""
        return self.device.alim_status == NETATMO_ALIM_STATUS_ONLINE

    @property
    @override
    def is_on(self) -> bool:
        """Return true if effective monitoring is possible for the camera (power allows)."""
        return self._monitoring and self._is_power_ok

    @property
    @override
    def motion_detection_enabled(self) -> bool:
        """Return motion detection state as False."""
        return False

    @property
    @override
    def available(self) -> bool:
        """Return whether the camera can currently operate."""
        if not super().available:
            return False
        if self._override_connection is not None:
            return self._override_connection
        return self.device.reachable is not False

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        return {
            "id": self.device.entity_id,
            "monitoring": self._monitoring,
            "sd_status": self.device.sd_status,
            "alim_status": self.device.alim_status,
            "is_local": self.device.is_local,
            "vpn_url": self.device.vpn_url,
            "local_url": self.device.local_url,
            "light_state": self._light_state,
        }

    @callback
    @override
    def async_update_callback(self) -> None:
        """Update the entity's state (fallback/default callback)."""
        self.async_home_update_callback()

    @callback
    def async_home_update_callback(self) -> None:
        """Update the entity's state from a full HOME poll (/homedata)."""

        home_publisher = self.data_handler.publisher[f"{HOME}-{self.home.entity_id}"]
        if home_publisher.last_error is None:
            self._override_connection = None

        self.data_handler.events[self.device.entity_id] = self.process_events(
            self.device.events
        )

        self.async_write_ha_state()

    @callback
    def async_event_update_callback(self) -> None:
        """Update entity state from an EVENT poll (/getevents)."""

        self.data_handler.events[self.device.entity_id] = self.process_events(
            self.device.events
        )

        self.async_write_ha_state()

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

    @override
    async def stream_source(self) -> str:
        """Return the stream source."""
        if self.device.is_local:
            await self.device.async_update_camera_urls()

        if self.device.local_url:
            return f"{self.device.local_url}/live/files/{self._quality}/index.m3u8"
        return f"{self.device.vpn_url}/live/files/{self._quality}/index.m3u8"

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


class NetatmoCamera(NetatmoBaseCamera):
    """Representation of a Netatmo camera."""

    _override_on: bool | None = None

    def __init__(
        self,
        netatmo_device: NetatmoDevice,
    ) -> None:
        """Initialize the camera."""
        super().__init__(netatmo_device)
        # Serialize async_turn_on and async_turn_off to prevent races on monitoring state and _override_on
        self._lock = asyncio.Lock()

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
                _LOGGER.info(
                    "Camera %s has received %s event, marking as unavailable",
                    data["camera_id"],
                    event_type,
                )
                self._override_connection = False
                self.device.mark_unreachable()
            elif event_type == EVENT_TYPE_OFF:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning monitoring off",
                    data["camera_id"],
                    event_type,
                )
                self._override_on = False
            elif event_type == EVENT_TYPE_CONNECTION:
                _LOGGER.info(
                    "Camera %s has received %s event, marking as available",
                    data["camera_id"],
                    event_type,
                )
                self._override_connection = True
            elif event_type == EVENT_TYPE_ON:
                _LOGGER.debug(
                    "Camera %s has received %s event, turning monitoring on",
                    data["camera_id"],
                    event_type,
                )
                self._override_on = True
            elif event_type == EVENT_TYPE_LIGHT_MODE:
                if data.get("sub_type"):
                    self._light_state = data["sub_type"]
                else:
                    _LOGGER.debug(
                        "Camera %s has received light mode event without sub_type",
                        data["camera_id"],
                    )

            self.async_write_ha_state()
            return

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        return {
            "id": self.device.entity_id,
            "monitoring": self._is_monitoring,
            "sd_status": self.device.sd_status,
            "alim_status": self.device.alim_status,
            "is_local": self.device.is_local,
            "vpn_url": self.device.vpn_url,
            "local_url": self.device.local_url,
            "light_state": self._light_state,
        }

    @callback
    @override
    def async_home_update_callback(self) -> None:
        """Update the entity's state from a full HOME poll (/homedata)."""

        home_publisher = self.data_handler.publisher[f"{HOME}-{self.home.entity_id}"]
        if home_publisher.last_error is None:
            self._override_connection = None
            self._override_on = None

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

    @property
    def _is_monitoring(self) -> bool:
        """Return true if native monitoring is desired/enabled on the camera."""
        if self._override_on is not None:
            return self._override_on
        return bool(self.device.monitoring)

    @property
    @override
    def is_on(self) -> bool:
        """Return whether monitoring is enabled and power allows it."""
        return self._is_monitoring and super().is_on

    @property
    @override
    def motion_detection_enabled(self) -> bool:
        """Return motion detection state derived directly from camera state."""
        return self._is_monitoring

    @property
    @override
    def supported_features(self) -> CameraEntityFeature:
        """Return supported features."""
        supported_features = CameraEntityFeature.ON_OFF
        supported_features |= CameraEntityFeature.STREAM
        return supported_features

    @override
    async def async_turn_off(self) -> None:
        """Turn off camera."""
        async with self._lock:
            if not self._is_power_ok:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="alimentation_not_available",
                    translation_placeholders={
                        "device_type": self.device_type,
                        "device_name": self.device.name,
                    },
                )
            try:
                await self.device.async_monitoring_off()
                self._override_on = False
                self.async_write_ha_state()
            except CAMERA_ERRORS as err:
                raise HomeAssistantError(f"Could not turn off camera: {err}") from err

    @override
    async def async_turn_on(self) -> None:
        """Turn on camera."""
        async with self._lock:
            if not self._is_power_ok:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="alimentation_not_available",
                    translation_placeholders={
                        "device_type": self.device_type,
                        "device_name": self.device.name,
                    },
                )
            try:
                await self.device.async_monitoring_on()
                self._override_on = True
                self.async_write_ha_state()
            except CAMERA_ERRORS as err:
                raise HomeAssistantError(f"Could not turn on camera: {err}") from err


class NetatmoDoorbell(NetatmoBaseCamera):
    """Representation of a Netatmo doorbell."""

    @override
    async def async_added_to_hass(self) -> None:
        """Entity created."""
        await super().async_added_to_hass()

        for event_type in DOORBELL_TRIGGERS:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"signal-{DOMAIN}-webhook-{event_type}",
                    self.handle_event,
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
                _LOGGER.info(
                    "Doorbell %s has received %s event, marking as unavailable",
                    data["camera_id"],
                    event_type,
                )
                self._override_connection = False
                self.device.mark_unreachable()

            elif event_type == EVENT_TYPE_CONNECTION:
                _LOGGER.info(
                    "Doorbell %s has received %s event, marking as available",
                    data["camera_id"],
                    event_type,
                )
                self._override_connection = True

            self.async_write_ha_state()
            return

    @property
    @override
    def supported_features(self) -> CameraEntityFeature:
        """Return supported features."""
        return CameraEntityFeature(0)
