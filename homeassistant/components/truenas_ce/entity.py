"""Base entity for the TrueNAS integration."""

from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.network import is_ipv6_address

from .const import DOMAIN
from .coordinator import TrueNASCoordinator


class TrueNASEntity(CoordinatorEntity[TrueNASCoordinator]):
    """Base class for TrueNAS entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TrueNASCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        info = coordinator.data.info
        host = entry.data[CONF_HOST]
        # A URL needs brackets around an IPv6 address; the client takes it bare.
        if is_ipv6_address(host):
            host = f"[{host}]"
        device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.system_id)},
            name=entry.title,
            manufacturer=info.manufacturer,
            model=info.product,
            serial_number=info.serial,
            configuration_url=f"https://{host}",
        )
        # Leave the key out when unknown: the registry would clear the stored version.
        if info.version is not None:
            device_info["sw_version"] = info.version
        self._attr_device_info = device_info
