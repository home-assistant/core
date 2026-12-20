"""Firmware update entities for Bosch Alarm panels and their network modules."""

from functools import partial
from typing import override

from bosch_alarm_mode2 import Panel
from bosch_alarm_mode2.firmware import (
    FirmwareCatalog,
    FirmwareCatalogError,
    FirmwareRelease,
)
from bosch_alarm_mode2.panel import NetworkModule

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import FIRMWARE_COORDINATOR_KEY, BoschAlarmFirmwareCoordinator
from .entity import BoschAlarmEntity, network_module_unique_id
from .types import BoschAlarmConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BoschAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up firmware update entities."""
    panel = config_entry.runtime_data
    unique_id = config_entry.unique_id or config_entry.entry_id
    coordinator = hass.data[FIRMWARE_COORDINATOR_KEY]

    if FirmwareCatalog.supports_panel(panel.model):
        async_add_entities([PanelFirmwareUpdate(panel, unique_id, coordinator)])

    known_modules: set[int] = set()
    device_registry = dr.async_get(hass)

    @callback
    def _async_sync_modules() -> None:
        # The panel reloads its module list before it reports a connection.
        entities: list[NetworkModuleFirmwareUpdate] = []
        for module in panel.network_modules:
            if module.index in known_modules:
                # A different module may have been fitted in the same slot.
                if device := device_registry.async_get_device_by_identifier(
                    (DOMAIN, network_module_unique_id(unique_id, module.index)),
                    config_entry.entry_id,
                ):
                    device_registry.async_update_device(
                        device.id,
                        serial_number=str(module.serial_number),
                        hw_version=module.hardware_version,
                    )
                continue
            if not FirmwareCatalog.supports_network_module(module):
                continue
            known_modules.add(module.index)
            entity = NetworkModuleFirmwareUpdate(
                hass, panel, unique_id, config_entry.entry_id, coordinator, module
            )
            # Removing a stale module device removes its entity; free the slot.
            entity.async_on_remove(partial(known_modules.discard, module.index))
            entities.append(entity)
        async_add_entities(entities)

    _async_sync_modules()
    panel.connection_status_observer.attach(_async_sync_modules)
    config_entry.async_on_unload(
        lambda: panel.connection_status_observer.detach(_async_sync_modules)
    )


class BoschAlarmFirmwareUpdate(BoschAlarmEntity, UpdateEntity):
    """Base firmware update entity backed by the shared firmware catalog."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE

    def __init__(
        self,
        panel: Panel,
        unique_id: str,
        coordinator: BoschAlarmFirmwareCoordinator,
    ) -> None:
        """Set up a firmware update entity."""
        super().__init__(panel, unique_id)
        self._coordinator = coordinator

    @property
    def _release(self) -> FirmwareRelease | None:
        try:
            return self._catalog_release(self._coordinator.data)
        except FirmwareCatalogError:
            # The catalog entries are only validated when looked up.
            return None

    def _catalog_release(self, catalog: FirmwareCatalog) -> FirmwareRelease | None:
        raise NotImplementedError

    @property
    @override
    def available(self) -> bool:
        """Return True if the panel is connected and the catalog was fetched."""
        return (
            super().available
            and self._coordinator.last_update_success
            and self._coordinator.data is not None
        )

    @property
    @override
    def latest_version(self) -> str | None:
        """Return the latest firmware version in the catalog."""
        return release.version if (release := self._release) else None

    @property
    @override
    def release_url(self) -> str | None:
        """Return the release notes URL of the latest firmware."""
        return release.release_notes_url if (release := self._release) else None

    async def async_update(self) -> None:
        """Request a refresh of the firmware catalog."""
        await self._coordinator.async_request_refresh()

    @override
    async def async_added_to_hass(self) -> None:
        """Observe the panel and the firmware catalog."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_listener(self.async_write_ha_state)
        )


class PanelFirmwareUpdate(BoschAlarmFirmwareUpdate):
    """Firmware update entity for a panel."""

    def __init__(
        self,
        panel: Panel,
        unique_id: str,
        coordinator: BoschAlarmFirmwareCoordinator,
    ) -> None:
        """Set up a panel firmware update entity."""
        super().__init__(panel, unique_id, coordinator)
        self._attr_unique_id = f"{unique_id}_firmware"

    @override
    def _catalog_release(self, catalog: FirmwareCatalog) -> FirmwareRelease | None:
        return catalog.panel_release(self.panel.model)

    @property
    @override
    def installed_version(self) -> str | None:
        """Return the firmware version on the panel."""
        return self.panel.firmware_version


class NetworkModuleFirmwareUpdate(BoschAlarmFirmwareUpdate):
    """Firmware update entity for a network module fitted to a panel."""

    def __init__(
        self,
        hass: HomeAssistant,
        panel: Panel,
        unique_id: str,
        config_entry_id: str,
        coordinator: BoschAlarmFirmwareCoordinator,
        module: NetworkModule,
    ) -> None:
        """Set up a network module firmware update entity."""
        super().__init__(panel, unique_id, coordinator)
        self._module = module
        module_unique_id = network_module_unique_id(unique_id, module.index)
        self._attr_unique_id = f"{module_unique_id}_firmware"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, module_unique_id)},
            translation_key="network_module",
            translation_placeholders={
                "panel": f"Bosch {panel.model.name}",
                "index": str(module.index),
            },
            manufacturer="Bosch Security Systems",
            serial_number=str(module.serial_number),
            hw_version=module.hardware_version,
            via_device_id=dr.async_get_device_id_by_identifier(
                hass, (DOMAIN, unique_id), config_entry_id=config_entry_id
            ),
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if the module is still fitted to the panel."""
        return super().available and self._current_module is not None

    @property
    def _current_module(self) -> NetworkModule | None:
        # The panel replaces its module list when it reloads after a reconnect.
        return next(
            (
                module
                for module in self.panel.network_modules
                if module.index == self._module.index
            ),
            None,
        )

    @override
    def _catalog_release(self, catalog: FirmwareCatalog) -> FirmwareRelease | None:
        if (module := self._current_module) is None:
            return None
        return catalog.network_module_release(module)

    @property
    @override
    def installed_version(self) -> str | None:
        """Return the firmware version on the network module."""
        return module.firmware_version if (module := self._current_module) else None
