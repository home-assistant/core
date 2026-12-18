"""Support for Iperf3 sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfDataRate
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import Iperf3ConfigEntry, Iperf3Data
from .const import ATTR_DOWNLOAD, ATTR_UPLOAD, ATTR_VERSION, DATA_UPDATED, DOMAIN

ATTR_PROTOCOL = "Protocol"
ATTR_REMOTE_HOST = "Remote Server"
ATTR_REMOTE_PORT = "Remote Port"


class Iperf3Sensor(StrEnum):
    """Iperf3 sensors."""

    DOWNLOAD = "download"
    UPLOAD = "upload"


class Iperf3EntityStateAttribute(StrEnum):
    """Iperf3 sensor attributes."""

    PROTOCOL = "protocol"
    REMOTE_HOST = "remote_host"
    REMOTE_PORT = "remote_port"
    VERSION = "version"


@dataclass(kw_only=True, frozen=True)
class Iperf3SensorEntityDescription(SensorEntityDescription):
    """Iperf3 sensor entity description."""

    value_fn: Callable[[dict[str, Any]], StateType]


SENSOR_TYPES: tuple[Iperf3SensorEntityDescription, ...] = (
    Iperf3SensorEntityDescription(
        key=Iperf3Sensor.DOWNLOAD,
        translation_key=Iperf3Sensor.DOWNLOAD,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        value_fn=lambda x: x.get(ATTR_DOWNLOAD),
    ),
    Iperf3SensorEntityDescription(
        key=Iperf3Sensor.UPLOAD,
        translation_key=Iperf3Sensor.UPLOAD,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        value_fn=lambda x: x.get(ATTR_UPLOAD),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: Iperf3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""

    client = config_entry.runtime_data

    async_add_entities(
        Iperf3SensorEntity(client, config_entry, description)
        for description in SENSOR_TYPES
    )


class Iperf3SensorEntity(RestoreSensor):
    """A Iperf3 sensor implementation."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    entity_description: Iperf3SensorEntityDescription

    def __init__(
        self,
        iperf3_data: Iperf3Data,
        entry: Iperf3ConfigEntry,
        description: Iperf3SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._entry = entry
        self._iperf3_data = iperf3_data
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, entry.entry_id)},
            sw_version=iperf3_data.data[ATTR_VERSION],
            manufacturer="ESnet: Energy Sciences Network",
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the device."""
        return self.entity_description.value_fn(self._iperf3_data.data)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        # State attributes are deprecated and will can be removed in 2027.07.0
        return {
            ATTR_PROTOCOL: self._iperf3_data.protocol,
            ATTR_REMOTE_HOST: self._iperf3_data.host,
            ATTR_REMOTE_PORT: self._iperf3_data.port,
            ATTR_VERSION: self._iperf3_data.data[ATTR_VERSION],
        }

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, DATA_UPDATED, self._schedule_immediate_update
            )
        )

        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value
        elif (state := await self.async_get_last_state()) and state.state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        ):
            self._attr_native_value = state.state

    def update(self) -> None:
        """Get the latest data and update the states."""
        data = self.entity_description.value_fn(self._iperf3_data.data)
        if data is not None:
            self._attr_native_value = data

    @callback
    def _schedule_immediate_update(self, host: str):
        if host == self._iperf3_data.host:
            if TYPE_CHECKING:
                assert isinstance(self.device_info, DeviceInfo)
            if self.device_info.sw_version != self._iperf3_data.data[ATTR_VERSION]:
                device_registry = dr.async_get(self.hass)
                if device_entry := device_registry.async_get_device_by_identifier(
                    (DOMAIN, self._entry.entry_id), self._entry.entry_id
                ):
                    device_registry.async_update_device(
                        device_entry.id, sw_version=self._iperf3_data.data[ATTR_VERSION]
                    )
                    self.device_info.sw_version = self._iperf3_data.data[ATTR_VERSION]

            self.async_schedule_update_ha_state(force_refresh=True)
