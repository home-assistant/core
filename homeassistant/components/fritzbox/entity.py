"""Support for AVM FRITZ!SmartHome devices."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Protocol, override

from pyfritzhome import FritzhomeDevice
from pyfritzhome.devicetypes.fritzhomeentitybase import FritzhomeEntityBase

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import FritzboxConfigEntry, FritzboxDataUpdateCoordinator


class FritzBoxEntity(CoordinatorEntity[FritzboxDataUpdateCoordinator], ABC):
    """Basis FritzBox entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FritzboxDataUpdateCoordinator,
        ain: str,
        entity_description: EntityDescription | None = None,
    ) -> None:
        """Initialize the FritzBox entity."""
        super().__init__(coordinator)

        self.ain = ain
        if entity_description is not None:
            self.entity_description = entity_description
            self._attr_unique_id = f"{ain}_{entity_description.key}"
        else:
            self._attr_unique_id = ain

    @property
    @abstractmethod
    def data(self) -> FritzhomeEntityBase:
        """Return data object from coordinator."""


class FritzBoxDeviceEntity(FritzBoxEntity):
    """Reflect FritzhomeDevice and construct FritzBoxDeviceEntity."""

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and self.data.present

    @property
    @override
    def data(self) -> FritzhomeDevice:
        """Return device data object from coordinator."""
        return self.coordinator.data.devices[self.ain]

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device specific attributes."""
        return DeviceInfo(identifiers={(DOMAIN, self.data.device_and_unit_id[0])})


class _SuitableEntityDescription(Protocol):
    """Entity description that tells which devices it suits."""

    @property
    def key(self) -> str:
        """Return the key of the description."""

    @property
    def suitable(self) -> Callable[[FritzhomeDevice], bool]:
        """Return the check for whether a device suits the description."""


@callback
def async_add_suitable_entities[_DescriptionT: _SuitableEntityDescription](
    entry: FritzboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    descriptions: tuple[_DescriptionT, ...],
    entity_factory: Callable[
        [FritzboxDataUpdateCoordinator, str, _DescriptionT], FritzBoxEntity
    ],
) -> None:
    """Add entities for suitable descriptions, also when they become suitable later."""
    coordinator = entry.runtime_data
    added: dict[str, set[str]] = {}

    @callback
    def _add_entities() -> None:
        """Add entities for suitable, not yet added descriptions."""
        devices = coordinator.data.devices
        # Forget removed devices so they get entities again if re-added.
        for ain in added.keys() - devices.keys():
            del added[ain]
        entities: list[FritzBoxEntity] = []
        for ain, device in devices.items():
            added_keys = added.setdefault(ain, set())
            # The values of a device are only known once it has been connected.
            for description in descriptions:
                if description.key not in added_keys and description.suitable(device):
                    added_keys.add(description.key)
                    entities.append(entity_factory(coordinator, ain, description))
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_entities))

    _add_entities()
