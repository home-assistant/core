"""Base entity for the TrueNAS integration."""

from yarl import URL

from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.network import is_ipv6_address

from .const import DOMAIN
from .coordinator import TrueNASCoordinator


def _configuration_url(host: str) -> str | None:
    """Return the URL of the TrueNAS web interface, or None if it can't be opened."""
    try:
        # The client takes an IPv6 address bare; a URL needs it in brackets.
        url = (
            URL.build(scheme="https", host=host)
            if is_ipv6_address(host)
            else URL(f"https://{host}")
        )
    except ValueError:
        return None
    # The registry rejects a URL without a host, and browsers reject an IPv6 zone ID
    # (https://[fe80::1%eth0]).
    if not url.host or "%" in url.host:
        return None
    return str(url)


class TrueNASEntity(CoordinatorEntity[TrueNASCoordinator]):
    """Base class for TrueNAS entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TrueNASCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        info = coordinator.data.info
        device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.system_id)},
            name=entry.title,
            manufacturer=info.manufacturer,
            model=info.product,
            serial_number=info.serial,
            configuration_url=_configuration_url(entry.data[CONF_HOST]),
        )
        # Leave the key out when unknown: the registry would clear the stored version.
        if info.version is not None:
            device_info.sw_version = info.version
        self._attr_device_info = device_info
