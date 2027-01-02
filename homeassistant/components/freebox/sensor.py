"""Support for Freebox devices (Freebox v6 and Freebox mini 4K)."""

import logging
from typing import TYPE_CHECKING, Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LAN_PORT_STATS_FAILED, WIFI_BAND_NAMES
from .entity import FreeboxHomeEntity
from .router import FreeboxConfigEntry, FreeboxRouter, lan_port_translation

_LOGGER = logging.getLogger(__name__)

CONNECTION_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="rate_down",
        translation_key="rate_down",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
    ),
    SensorEntityDescription(
        key="rate_up",
        translation_key="rate_up",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
    ),
    SensorEntityDescription(
        key="state",
        translation_key="connection_state",
        device_class=SensorDeviceClass.ENUM,
        options=["going_up", "up", "going_down", "down"],
    ),
    SensorEntityDescription(
        key="ipv4",
        translation_key="ipv4",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="ipv6",
        translation_key="ipv6",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="bandwidth_down",
        translation_key="bandwidth_down",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BITS_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="bandwidth_up",
        translation_key="bandwidth_up",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BITS_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="bytes_down",
        translation_key="bytes_down",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="bytes_up",
        translation_key="bytes_up",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
    ),
)

CALL_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="missed",
        translation_key="missed",
        native_unit_of_measurement="calls",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

DISK_PARTITION_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="partition_free_space",
        translation_key="partition_free_space",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

LAN_PORT_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="rx_bytes_rate",
        translation_key="port_rx_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="tx_bytes_rate",
        translation_key="port_tx_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        entity_registry_enabled_default=False,
    ),
)

LAN_PORT_SPEED_SENSOR = SensorEntityDescription(
    key="speed",
    translation_key="port_link_speed",
    device_class=SensorDeviceClass.DATA_RATE,
    native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
    entity_category=EntityCategory.DIAGNOSTIC,
)

WIFI_CLIENTS_SENSOR = SensorEntityDescription(
    key="sta_count",
    translation_key="wifi_clients",
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FreeboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    router = entry.runtime_data

    _LOGGER.debug(
        "%s - %s - %s temperature sensors",
        router.name,
        router.mac,
        len(router.sensors_temperature),
    )
    entities: list[SensorEntity] = [
        FreeboxSensor(
            router,
            SensorEntityDescription(
                key=sensor_id,
                name=sensor_name,
                native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                device_class=SensorDeviceClass.TEMPERATURE,
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )
        for sensor_id, sensor_name in router.sensors_temperature_names.items()
    ]

    _LOGGER.debug(
        "%s - %s - %s fan sensors",
        router.name,
        router.mac,
        len(router.sensors_fan_names),
    )
    entities.extend(
        FreeboxSensor(
            router,
            SensorEntityDescription(
                key=fan_id,
                name=fan_name,
                native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
                icon="mdi:fan",
            ),
        )
        for fan_id, fan_name in router.sensors_fan_names.items()
    )

    entities.extend(
        [FreeboxSensor(router, description) for description in CONNECTION_SENSORS]
    )
    entities.extend(
        [FreeboxCallSensor(router, description) for description in CALL_SENSORS]
    )

    _LOGGER.debug("%s - %s - %s disk(s)", router.name, router.mac, len(router.disks))
    entities.extend(
        FreeboxDiskSensor(router, disk, partition, description)
        for disk in router.disks.values()
        for partition in disk["partitions"].values()
        for description in DISK_PARTITION_SENSORS
    )

    entities.extend(
        FreeboxLanPortRateSensor(router, port_id, description)
        for port_id in router.lan_ports
        for description in LAN_PORT_SENSORS
    )
    entities.extend(
        FreeboxLanPortSpeedSensor(router, port_id, LAN_PORT_SPEED_SENSOR)
        for port_id in router.lan_ports
    )

    entities.extend(
        FreeboxBatterySensor(router, node, endpoint)
        for node in router.home_devices.values()
        for endpoint in node["show_endpoints"]
        if (
            endpoint["name"] == "battery"
            and endpoint["ep_type"] == "signal"
            and endpoint.get("value") is not None
        )
    )

    if entities:
        async_add_entities(entities, True)

    tracked_wifi_networks: set[str] = set()

    @callback
    def async_add_wifi_sensors() -> None:
        """Add a sensor for each Wi-Fi network not seen before."""
        new_networks = [
            bss_id
            for bss_id in router.wifi_networks
            if bss_id not in tracked_wifi_networks
        ]
        tracked_wifi_networks.update(new_networks)
        async_add_entities(
            FreeboxWifiClientsSensor(router, bss_id, WIFI_CLIENTS_SENSOR)
            for bss_id in new_networks
        )

    # The networks can be missing at setup and new ones can be created later
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, router.signal_sensor_update, async_add_wifi_sensors
        )
    )
    async_add_wifi_sensors()


class FreeboxSensor(SensorEntity):
    """Representation of a Freebox sensor."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self, router: FreeboxRouter, description: SensorEntityDescription
    ) -> None:
        """Initialize a Freebox sensor."""
        self.entity_description = description
        self._router = router
        self._attr_unique_id = f"{router.mac} {description.key}"
        self._attr_device_info = router.device_info

    @callback
    def async_update_state(self) -> None:
        """Update the Freebox sensor."""
        state = self._router.sensors[self.entity_description.key]
        if self.native_unit_of_measurement == UnitOfDataRate.KILOBYTES_PER_SECOND:
            self._attr_native_value = round(state / 1000, 2)
        else:
            self._attr_native_value = state

    @property
    @override
    def available(self) -> bool:
        """Return True if the last update of the Freebox succeeded."""
        return self._router.available and super().available

    @callback
    def async_on_demand_update(self) -> None:
        """Update state."""
        self.async_update_state()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register state update callback."""
        self.async_update_state()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._router.signal_sensor_update,
                self.async_on_demand_update,
            )
        )


class FreeboxCallSensor(FreeboxSensor):
    """Representation of a Freebox call sensor."""

    def __init__(
        self, router: FreeboxRouter, description: SensorEntityDescription
    ) -> None:
        """Initialize a Freebox call sensor."""
        super().__init__(router, description)
        self._call_list_for_type: list[dict[str, Any]] = []

    @callback
    @override
    def async_update_state(self) -> None:
        """Update the Freebox call sensor."""
        self._call_list_for_type = []
        if self._router.call_list:
            for call in self._router.call_list:
                if not call["new"]:
                    continue
                if self.entity_description.key == call["type"]:
                    self._call_list_for_type.append(call)

        self._attr_native_value = len(self._call_list_for_type)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return device specific state attributes."""
        return {
            dt_util.utc_from_timestamp(call["datetime"]).isoformat(): call["name"]
            for call in self._call_list_for_type
        }


class FreeboxDiskSensor(FreeboxSensor):
    """Representation of a Freebox disk sensor."""

    def __init__(
        self,
        router: FreeboxRouter,
        disk: dict[str, Any],
        partition: dict[str, Any],
        description: SensorEntityDescription,
    ) -> None:
        """Initialize a Freebox disk sensor."""
        super().__init__(router, description)
        self._disk_id = disk["id"]
        self._partition_id = partition["id"]
        self._attr_translation_placeholders = {"partition": partition["label"]}
        self._attr_unique_id = (
            f"{router.mac} {description.key} {disk['id']} {partition['id']}"
        )

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, disk["id"])},
            model=disk["model"],
            name=f"Disk {disk['id']}",
            sw_version=disk["firmware"],
            via_device_id=dr.async_get_device_id_by_identifier(
                router.hass,
                (DOMAIN, router.mac),
                config_entry_id=router.config_entry.entry_id,
            ),
        )

    @callback
    @override
    def async_update_state(self) -> None:
        """Update the Freebox disk sensor."""
        value = None
        disk = self._router.disks.get(self._disk_id)
        partition = disk["partitions"].get(self._partition_id) if disk else None
        # The Freebox can renumber its partitions, e.g. after a firmware update
        self._attr_available = partition is not None
        if partition and partition.get("total_bytes"):
            value = round(partition["free_bytes"] * 100 / partition["total_bytes"], 2)
        self._attr_native_value = value


class FreeboxLanPortSensor(FreeboxSensor):
    """Representation of a Freebox LAN port sensor."""

    def __init__(
        self,
        router: FreeboxRouter,
        port_id: int,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize a Freebox LAN port sensor."""
        super().__init__(router, description)
        self._port_id = port_id
        if TYPE_CHECKING:
            assert description.translation_key
        self._attr_translation_key, self._attr_translation_placeholders = (
            lan_port_translation(router.lan_ports[port_id], description.translation_key)
        )
        self._attr_unique_id = f"{router.mac} lan_port {port_id} {description.key}"


class FreeboxLanPortRateSensor(FreeboxLanPortSensor):
    """Representation of a Freebox LAN port traffic sensor."""

    @override
    async def async_added_to_hass(self) -> None:
        """Ask the router to fetch the stats of this port."""
        self._router.lan_ports_stats_listeners[self._port_id] += 1
        self.async_on_remove(self._release_stats)
        await super().async_added_to_hass()

    @callback
    def _release_stats(self) -> None:
        """Stop fetching the stats of this port."""
        self._router.lan_ports_stats_listeners[self._port_id] -= 1

    @callback
    @override
    def async_update_state(self) -> None:
        """Update the Freebox LAN port traffic sensor."""
        stats = self._router.lan_ports[self._port_id]["stats"]
        self._attr_available = stats != LAN_PORT_STATS_FAILED
        self._attr_native_value = (
            stats.get(self.entity_description.key) if isinstance(stats, dict) else None
        )


class FreeboxLanPortSpeedSensor(FreeboxLanPortSensor):
    """Representation of a Freebox LAN port negotiated speed."""

    @callback
    @override
    def async_update_state(self) -> None:
        """Update the Freebox LAN port speed sensor."""
        port = self._router.lan_ports[self._port_id]
        # A port that is down still reports a speed
        self._attr_native_value = int(port["speed"]) if port["link"] == "up" else None


class FreeboxWifiClientsSensor(FreeboxSensor):
    """Representation of the number of clients of a Freebox Wi-Fi network."""

    def __init__(
        self,
        router: FreeboxRouter,
        bss_id: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize a Freebox Wi-Fi clients sensor."""
        super().__init__(router, description)
        self._bss_id = bss_id
        network = router.wifi_networks[bss_id]
        self._ssid: str = network["ssid"]
        self._band: str | None = network["band"]
        self._set_name_translation()
        self._attr_unique_id = f"{router.mac} wifi {bss_id} {description.key}"

    def _set_name_translation(self) -> None:
        """Set the translation of the name from the SSID and band."""
        placeholders = {"ssid": self._ssid}
        if self._band:
            self._attr_translation_key = "wifi_clients"
            placeholders["band"] = WIFI_BAND_NAMES.get(self._band.lower(), self._band)
        else:
            self._attr_translation_key = "wifi_clients_unknown_band"
        self._attr_translation_placeholders = placeholders

    @callback
    @override
    def async_update_state(self) -> None:
        """Update the Freebox Wi-Fi clients sensor."""
        network = self._router.wifi_networks.get(self._bss_id)
        self._attr_available = network is not None
        if network is None:
            return
        self._attr_native_value = network["sta_count"]
        # Keep the last known band if it is missing
        ssid, band = network["ssid"], network["band"] or self._band
        if (ssid, band) != (self._ssid, self._band):
            self._ssid, self._band = ssid, band
            self._set_name_translation()
            # The name is cached, drop it so it is built again
            self.__dict__.pop("_name_translation_key", None)
            self.__dict__.pop("name", None)


class FreeboxBatterySensor(FreeboxHomeEntity, SensorEntity):
    """Representation of a Freebox battery sensor."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE

    @property
    @override
    def native_value(self) -> int:
        """Return the current state of the device."""
        return self.get_value("signal", "battery")
