"""Support for Freebox devices (Freebox v6 and Freebox mini 4K)."""

import asyncio
import logging
from typing import Any, override

from aiohttp import ClientError
from freebox_api.exceptions import AuthorizationError, HttpRequestError

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import FreeboxHomeCategory
from .entity import FreeboxHomeEntity
from .router import FreeboxConfigEntry, FreeboxRouter, lan_port_translation

_LOGGER = logging.getLogger(__name__)


RAID_SENSORS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="raid_degraded",
        translation_key="raid_degraded",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FreeboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    router = entry.runtime_data

    _LOGGER.debug("%s - %s - %s raid(s)", router.name, router.mac, len(router.raids))

    binary_entities: list[BinarySensorEntity] = [
        FreeboxRaidDegradedSensor(router, raid, description)
        for raid in router.raids.values()
        for description in RAID_SENSORS
    ]
    binary_entities.extend(
        FreeboxLanPortLinkSensor(router, port_id) for port_id in router.lan_ports
    )

    for node in router.home_devices.values():
        if node["category"] == FreeboxHomeCategory.PIR:
            binary_entities.append(FreeboxPirSensor(router, node))
        elif node["category"] == FreeboxHomeCategory.DWS:
            binary_entities.append(FreeboxDwsSensor(router, node))

        binary_entities.extend(
            FreeboxCoverSensor(router, node)
            for endpoint in node["show_endpoints"]
            if (
                endpoint["name"] == "cover"
                and endpoint["ep_type"] == "signal"
                and endpoint.get("value") is not None
            )
        )

    async_add_entities(binary_entities, True)


class FreeboxHomeBinarySensor(FreeboxHomeEntity, BinarySensorEntity):
    """Representation of a Freebox binary sensor."""

    _endpoint_name = "trigger"
    # The router update refreshes the state; homeassistant.update_entity reads it on request
    _attr_should_poll = False

    def __init__(
        self,
        router: FreeboxRouter,
        node: dict[str, Any],
        sub_node: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a Freebox binary sensor."""
        super().__init__(router, node, sub_node)
        self._command_id = self.get_command_id(
            node["type"]["endpoints"], "signal", self._endpoint_name
        )
        self._attr_is_on = self._edit_state(
            self.get_value("signal", self._endpoint_name)
        )
        # One read at a time, so a slow response cannot overwrite a newer state
        self._read_lock = asyncio.Lock()

    @override
    async def async_update_signal(self) -> None:
        """Update name & state once any running read is done."""
        async with self._read_lock:
            self._attr_is_on = self._edit_state(
                await self.get_home_endpoint_value(self._command_id)
            )
            await FreeboxHomeEntity.async_update_signal(self)

    async def async_update(self) -> None:
        """Read the sensor on request (homeassistant.update_entity)."""
        async with self._read_lock:
            try:
                value = await self.get_home_endpoint_value(self._command_id)
            except (
                AuthorizationError,
                HttpRequestError,
                ClientError,
                TimeoutError,
                RuntimeError,
            ):
                return  # Keep the last known state, the router update still applies
            self._attr_is_on = self._edit_state(value)

    def _edit_state(self, state: bool | None) -> bool | None:
        """Edit state depending on endpoint name."""
        if state is None:
            return None
        if self._endpoint_name == "trigger":
            return not state
        return state


class FreeboxPirSensor(FreeboxHomeBinarySensor):
    """Representation of a Freebox motion binary sensor."""

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _attr_name = None


class FreeboxDwsSensor(FreeboxHomeBinarySensor):
    """Representation of a Freebox door opener binary sensor."""

    _attr_device_class = BinarySensorDeviceClass.DOOR
    _attr_name = None


class FreeboxCoverSensor(FreeboxHomeBinarySensor):
    """Represent a Freebox plastic removal cover sensor.

    Applies to some sensors: motion detector,
    door opener detector, etc.
    """

    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "cover"

    _endpoint_name = "cover"

    def __init__(self, router: FreeboxRouter, node: dict[str, Any]) -> None:
        """Initialize a cover for another device."""
        cover_node = next(
            filter(
                lambda x: x["name"] == self._endpoint_name and x["ep_type"] == "signal",
                node["type"]["endpoints"],
            ),
            None,
        )
        super().__init__(router, node, cover_node)


class FreeboxRaidDegradedSensor(BinarySensorEntity):
    """Representation of a Freebox raid sensor."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        router: FreeboxRouter,
        raid: dict[str, Any],
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize a Freebox raid degraded sensor."""
        self.entity_description = description
        self._router = router
        self._attr_device_info = router.device_info
        self._raid = raid
        self._attr_translation_placeholders = {"id": str(raid["id"])}
        self._attr_unique_id = (
            f"{router.mac} {description.key} {raid['name']} {raid['id']}"
        )

    @callback
    def async_update_state(self) -> None:
        """Update the Freebox Raid sensor."""
        self._raid = self._router.raids[self._raid["id"]]

    @property
    @override
    def available(self) -> bool:
        """Return True if the last update of the Freebox succeeded."""
        return self._router.available and super().available

    @property
    @override
    def is_on(self) -> bool:
        """Return true if degraded."""
        return self._raid["degraded"]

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


class FreeboxLanPortLinkSensor(BinarySensorEntity):
    """Representation of a Freebox LAN port link."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, router: FreeboxRouter, port_id: int) -> None:
        """Initialize a Freebox LAN port link sensor."""
        self._router = router
        self._port_id = port_id
        self._attr_device_info = router.device_info
        self._attr_translation_key, self._attr_translation_placeholders = (
            lan_port_translation(router.lan_ports[port_id], "port_link")
        )
        self._attr_unique_id = f"{router.mac} lan_port {port_id} link"

    @property
    @override
    def available(self) -> bool:
        """Return True if the last update of the Freebox succeeded."""
        return self._router.available and super().available

    @property
    @override
    def is_on(self) -> bool:
        """Return true if something is plugged in the port."""
        return self._router.lan_ports[self._port_id]["link"] == "up"

    @override
    async def async_added_to_hass(self) -> None:
        """Register state update callback."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._router.signal_sensor_update,
                self.async_write_ha_state,
            )
        )
