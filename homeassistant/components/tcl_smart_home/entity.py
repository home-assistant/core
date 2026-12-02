"""Base entities for TCL Smart Home."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, override

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from tcl_iot_cloud.model import (
    device_is_available,
    model_properties,
    property_icon,
    property_identifier,
)

from .capabilities import capability, profile_kind, reviewed_property_name
from .const import CONF_COUNTRY_CODE, DOMAIN
from .coordinator import TCLCoordinator, TCLDeviceData


class TCLDeviceEntity(CoordinatorEntity[TCLCoordinator]):
    """Base entity for a TCL device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TCLCoordinator,
        device_data: TCLDeviceData,
    ) -> None:
        """Initialize the device entity."""
        super().__init__(coordinator)
        self._device_id = device_data.device_id
        self._attr_unique_id = self._device_id

    @property
    def display_language(self) -> str:
        """Return zh-Hans for CN accounts, otherwise English labels."""
        entry = self.coordinator.entry
        return "zh-Hans" if entry.data.get(CONF_COUNTRY_CODE, "CN") == "CN" else "en"

    @property
    def device_data(self) -> TCLDeviceData:
        """Return the latest coordinator payload for this device."""
        return self.coordinator.get_device(self._device_id) or TCLDeviceData(
            {}, {}, {}, status_ok=False
        )

    @property
    def device(self) -> dict[str, Any]:
        """Return the device metadata."""
        return self.device_data.device

    @property
    def status(self) -> dict[str, Any]:
        """Return the latest status map."""
        return self.device_data.status

    @property
    def properties(self) -> list[dict[str, Any]]:
        """Return TSL properties for the device model."""
        return model_properties(self.device_data.model)

    @property
    @override
    def available(self) -> bool:
        """Return True if the entity is available."""
        if not super().available:
            return False
        if not self.device_data.status_ok:
            return False
        return device_is_available(
            self.device, profile_kind(self.device), self.status
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device registry info."""
        family = self.device.get("family")
        family_name = family.get("familyName") if isinstance(family, Mapping) else None
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=str(
                self.device.get("nickName")
                or self.device.get("name")
                or self.device.get("deviceName")
                or self._device_id
            ),
            manufacturer="TCL",
            model=str(
                self.device.get("productKey") or self.device.get("category") or "TCL"
            ),
            serial_number=self._device_id,
            suggested_area=str(self.device.get("locationName") or family_name or "")
            or None,
        )

    async def async_set_property(self, property_name_value: str, value: Any) -> None:
        """Write one TSL property through the coordinator."""
        await self.coordinator.async_set_property(
            self._device_id,
            property_name_value,
            value,
        )


class TCLPropertyEntity(TCLDeviceEntity):
    """Base entity backed by one TSL property."""

    def __init__(
        self,
        coordinator: TCLCoordinator,
        device_data: TCLDeviceData,
        prop: Mapping[str, Any],
    ) -> None:
        """Initialize a property-backed entity."""
        super().__init__(coordinator, device_data)
        rule = capability(device_data.device, device_data.model, dict(prop))
        self._attr_entity_registry_enabled_default = rule.enabled
        self._attr_entity_category = (
            EntityCategory.DIAGNOSTIC
            if rule.tier == "diagnostic"
            else (
                EntityCategory.CONFIG
                if rule.tier == "advanced" and rule.writable
                else None
            )
        )
        self._property = dict(prop)
        identifier = property_identifier(self._property)
        self._property_id = identifier
        self._attr_unique_id = f"{self._device_id}_{identifier}"
        self._attr_icon = property_icon(self._property)
        # Account route fixes capability language independently of HA's locale.
        self._attr_translation_key = None
        self._attr_name = reviewed_property_name(
            device_data.device, device_data.model, self._property, self.display_language
        )

    @property
    def tsl_property(self) -> dict[str, Any]:
        """Return the TSL property definition."""
        return self._property

    @property
    def property_id(self) -> str:
        """Return the TSL property identifier."""
        return self._property_id

    @property
    def value(self) -> Any:
        """Return the current property value."""
        return self.status.get(self._property_id)

    async def async_write_value(self, value: Any) -> None:
        """Write this property's value."""
        await self.async_set_property(self._property_id, value)
