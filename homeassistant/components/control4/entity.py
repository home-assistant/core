"""The Control4 integration."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
import logging
from typing import override

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import Control4RuntimeData
from .const import (
    CONTROL4_CATEGORY_COMFORT,
    CONTROL4_CATEGORY_COVERS,
    CONTROL4_CATEGORY_LIGHTS,
    CONTROL4_ENTITY_TYPE,
    DOMAIN,
)
from .coordinator import Control4DataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

_GENERIC_COVER_NAMES = {"blind", "blinds", "curtain", "curtains", "shade", "shades"}


@dataclass(frozen=True, slots=True)
class Control4EntityInfo:
    """Names and identifiers for a Control4 entity and its device."""

    idx: int
    name: str | None
    device_id: int
    device_name: str | None
    manufacturer: str | None = None
    model: str | None = None
    suggested_area: str | None = None


def _light_device_name(
    parent: str | None, proxy: str | None, model: str | None, room: str | None
) -> str | None:
    """Prefer the proxy unless only the parent has a descriptive name."""
    generic = {
        "light",
        "dimmer",
        "switch",
        "relay",
        "outlet",
        "wireless dimmer",
        "wireless switch",
        (model or "").strip().casefold(),
    }
    if not proxy or not proxy.strip():
        return parent
    parent_name = (parent or "").strip().casefold()
    proxy_name = proxy.strip().casefold()
    room_name = (room or "").strip().casefold()
    if (
        parent_name
        and parent_name not in generic
        and (proxy_name in generic or proxy_name == room_name)
    ):
        return parent
    return proxy


def _cover_device_name(
    parent: str | None, proxy: str | None, model: str | None, room: str | None
) -> str | None:
    """Use a proxy label only when it describes the entire cover device."""
    if (
        parent
        and parent not in (model, room)
        and parent.strip().casefold() not in _GENERIC_COVER_NAMES
    ):
        return parent
    if proxy and proxy.strip().casefold() not in _GENERIC_COVER_NAMES:
        return proxy
    return room or proxy or parent


def _thermostat_names(room: str, name: str | None) -> tuple[str, str | None]:
    """Keep room context for the thermostat and its temperature and humidity sensors."""
    if not name or not name.casefold().startswith(room.casefold()):
        return room, name

    # A measurement belongs on the entity so the sensors don't repeat it.
    prefix, _, measurement = name.rpartition(" ")
    if prefix.casefold() == room.casefold() and measurement.casefold() in (
        "temperature",
        "humidity",
    ):
        return room, measurement
    return name, None


def iter_proxies(
    hass: HomeAssistant, runtime_data: Control4RuntimeData, category: str
) -> Iterator[Control4EntityInfo]:
    """Resolve parent devices across categories, including uncategorized parents."""
    items = runtime_data.director_all_items
    parents = {item["id"]: item for item in items if "id" in item}
    counts: Counter[int] = Counter()
    thermostat_parents: set[int] = set()
    cover_parents: set[int] = set()
    for proxy in items:
        if proxy.get("type") != CONTROL4_ENTITY_TYPE or "parentId" not in proxy:
            continue
        counts[proxy["parentId"]] += 1
        if CONTROL4_CATEGORY_COMFORT in proxy.get("categories", ()):
            thermostat_parents.add(proxy["parentId"])
        if CONTROL4_CATEGORY_COVERS in proxy.get("categories", ()):
            cover_parents.add(proxy["parentId"])
    areas = ar.async_get(hass)
    for item in items:
        if (
            category not in item.get("categories", ())
            or item.get("type") != CONTROL4_ENTITY_TYPE
        ):
            continue
        try:
            idx = item["id"]
            parent_id = item["parentId"]
            name = (
                item.get("name")
                if category == CONTROL4_CATEGORY_COMFORT
                else item["name"]
            )
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s", item
            )
            continue

        parent = parents.get(parent_id, {})
        room = parent.get("roomName")
        model = parent.get("model")
        device_name = parent.get("name")
        # A shared device must have the same name for all its proxies.
        if counts[parent_id] == 1:
            room = room or item.get("roomName")
            if category == CONTROL4_CATEGORY_COMFORT and room:
                device_name, name = _thermostat_names(room, name)
            elif category == CONTROL4_CATEGORY_LIGHTS:
                device_name = _light_device_name(device_name, name, model, room)
                name = None
            elif category == CONTROL4_CATEGORY_COVERS:
                device_name = _cover_device_name(device_name, name, model, room)
            elif name and (not device_name or device_name in (model, room)):
                device_name = name
            if device_name == name:
                name = None
        elif (
            room
            and parent_id in thermostat_parents
            and (
                not device_name
                or device_name == model
                or device_name.strip().casefold()
                in ("thermostat", "residential thermostat v2")
            )
        ):
            device_name = room
        elif parent_id in cover_parents:
            device_name = _cover_device_name(device_name, None, model, room)

        # Home Assistant creates missing suggested areas automatically.
        area = areas.async_get_area_by_name(room) if room else None
        yield Control4EntityInfo(
            idx=idx,
            name=name,
            device_id=parent_id,
            device_name=device_name or model or parent.get("roomName"),
            manufacturer=parent.get("manufacturer"),
            model=model,
            suggested_area=area.name if area else None,
        )


class Control4Entity(CoordinatorEntity[Control4DataUpdateCoordinator]):
    """Base entity for Control4."""

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        coordinator: Control4DataUpdateCoordinator,
        info: Control4EntityInfo,
    ) -> None:
        """Initialize a Control4 entity."""
        super().__init__(coordinator)
        self.runtime_data = runtime_data
        self._attr_name = info.name
        self._attr_unique_id = str(info.idx)
        self._idx = info.idx
        self._info = info

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._info.device_id))},
            manufacturer=self._info.manufacturer,
            model=self._info.model,
            name=self._info.device_name,
            suggested_area=self._info.suggested_area,
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self.runtime_data.controller_unique_id),
                config_entry_id=self.coordinator.config_entry.entry_id,
            ),
        )
