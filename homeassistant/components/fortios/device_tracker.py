"""FortiOS device tracking and legacy YAML migration."""

import logging
from typing import Any, override

from aiofortiosapi import FortiOSError
import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    DeviceScanner,
    ScannerEntity,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .client import FortiOSClient, FortiOSDevice, UnsupportedVersion
from .const import DOMAIN
from .coordinator import FortiOSConfigEntry, FortiOSCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0
PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Required(probatio.Secret(CONF_TOKEN)): cv.string,
        probatio.Optional(CONF_VERIFY_SSL, default=False): cv.boolean,
    }
)


async def async_get_scanner(
    hass: HomeAssistant, config: ConfigType
) -> FortiOSLegacyScanner | None:
    """Keep YAML tracking working until the user migrates manually."""
    platform_config = config[DEVICE_TRACKER_DOMAIN]
    ir.async_create_issue(
        hass,
        DOMAIN,
        "legacy_migration",
        breaks_in_ha_version="2027.5.0",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="legacy_migration",
        learn_more_url="https://www.home-assistant.io/integrations/fortios/#migrating-an-existing-yaml-configuration",
    )
    try:
        client = FortiOSClient(hass, platform_config)
        await client.connect()
    except UnsupportedVersion:
        _LOGGER.error("FortiOS 6.4.3 or newer is required")
        return None
    except FortiOSError:
        _LOGGER.error("Failed to connect to FortiOS")
        return None
    return FortiOSLegacyScanner(client)


class FortiOSLegacyScanner(DeviceScanner):
    """Continue scanning for clients while the legacy platform is configured."""

    def __init__(self, client: FortiOSClient) -> None:
        """Initialize the legacy scanner."""
        self._client = client
        self._devices: dict[str, FortiOSDevice] = {}

    @override
    async def async_scan_devices(self) -> list[str]:
        """Return the currently online clients."""
        try:
            self._devices = await self._client.update()
        except FortiOSError:
            _LOGGER.warning("Failed to update FortiOS legacy device tracker")
            return []
        return [mac for mac, device in self._devices.items() if device.online]

    @override
    async def async_get_device_name(self, device: str) -> str | None:
        """Return the latest known client name."""
        if client := self._devices.get(device):
            return client.hostname
        return None

    @override
    async def async_get_extra_attributes(self, device: str) -> dict[str, Any]:
        """Return no additional legacy attributes."""
        return {}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FortiOSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Restore registered clients and discover online clients."""
    coordinator = entry.runtime_data
    known: set[str] = set()
    registry = er.async_get(hass)
    prefix = f"{coordinator.client.serial}_"
    restored = []
    for entity in registry.entities.get_entries_for_config_entry_id(entry.entry_id):
        if (
            entity.domain != "device_tracker"
            or entity.platform != DOMAIN
            or not entity.unique_id.startswith(prefix)
        ):
            continue
        mac = entity.unique_id.removeprefix(prefix)
        known.add(mac)
        restored.append(FortiOSTracker(coordinator, mac, entity.original_name))
    async_add_entities(restored)

    @callback
    def async_discover_devices() -> None:
        """Discover clients when they first come online."""
        entities = []
        for mac, device in coordinator.data.items():
            if mac in known or not device.online:
                continue
            known.add(mac)
            entities.append(FortiOSTracker(coordinator, mac))
        async_add_entities(entities)

    async_discover_devices()
    entry.async_on_unload(coordinator.async_add_listener(async_discover_devices))


class FortiOSTracker(CoordinatorEntity[FortiOSCoordinator], ScannerEntity):
    """A FortiOS client whose state comes from one shared scan."""

    def __init__(
        self, coordinator: FortiOSCoordinator, mac: str, name: str | None = None
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._mac = mac
        self._attr_unique_id = f"{coordinator.client.serial}_{mac}"
        device = coordinator.data.get(mac)
        self._attr_name = (
            (device.hostname if device else None) or name or mac.replace(":", "_")
        )
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, mac)}, name=self._attr_name
        )

    @property
    @override
    def unique_id(self) -> str | None:
        """Identify this client within its FortiGate device."""
        return self._attr_unique_id

    @property
    @override
    def mac_address(self) -> str:
        """Return the MAC address."""
        return self._mac

    @property
    @override
    def hostname(self) -> str | None:
        """Return the most recently reported hostname."""
        if device := self.coordinator.data.get(self._mac):
            return device.hostname
        return None

    @property
    @override
    def is_connected(self) -> bool:
        """Preserve the configured consider-home grace period."""
        last_seen = self.coordinator.last_seen.get(self._mac)
        return bool(
            last_seen is not None
            and (dt_util.utcnow() - last_seen).total_seconds()
            < self.coordinator.consider_home
        ) or bool((device := self.coordinator.data.get(self._mac)) and device.online)
