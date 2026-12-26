"""Support for the lock mode of local Mill heaters."""

from typing import cast, override

from aiohttp import ClientError
from mill_local import Mill as MillLocal

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONNECTION_TYPE, DOMAIN, LOCAL, MANUFACTURER
from .coordinator import MillConfigEntry, MillDataUpdateCoordinator

PARALLEL_UPDATES = 1

NO_LOCK = "no_lock"
CHILD_LOCK = "child_lock"
COMMERCIAL_LOCK = "commercial_lock"

LOCK_MODES = {
    "No lock": NO_LOCK,
    "Child lock": CHILD_LOCK,
    "Commercial lock": COMMERCIAL_LOCK,
}


def _lock_option(lock_active: object) -> str | None:
    """Return the select option for a lock status reported by the heater."""
    return LOCK_MODES.get(lock_active) if isinstance(lock_active, str) else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the lock mode on local devices that report it."""
    if entry.data.get(CONNECTION_TYPE) != LOCAL:
        return
    coordinator = entry.runtime_data
    connection = cast(MillLocal, coordinator.mill_data_connection)
    if (
        connection.mac_address
        and _lock_option(coordinator.data.get("lock_active")) is not None
    ):
        async_add_entities([MillLockModeSelect(coordinator, connection)])


class MillLockModeSelect(CoordinatorEntity[MillDataUpdateCoordinator], SelectEntity):
    """Select the active lock mode of a local Mill heater."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_options = list(LOCK_MODES.values())
    _attr_translation_key = "lock_mode"

    def __init__(
        self, coordinator: MillDataUpdateCoordinator, connection: MillLocal
    ) -> None:
        """Initialize the lock mode select."""
        super().__init__(coordinator)
        self._connection = connection
        self._attr_unique_id = f"{connection.mac_address}_lock_mode"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, connection.mac_address)},
            configuration_url=connection.url,
            manufacturer=MANUFACTURER,
            model="Generation 3",
            name=connection.name,
            sw_version=connection.version,
        )

    @property
    @override
    def current_option(self) -> str | None:
        """Return the lock mode reported in control status."""
        return _lock_option(self.coordinator.data.get("lock_active"))

    @property
    @override
    def available(self) -> bool:
        """Return whether the heater reports a known lock mode."""
        return super().available and self.current_option is not None

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the lock mode and confirm it in the heater's control status."""
        enabled = option != NO_LOCK
        if not enabled:
            # The active lock may have changed in the Mill app since the last poll.
            await self.coordinator.async_refresh()
            lock = self.current_option
            if not self.coordinator.last_update_success or lock is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="read_lock_failed"
                )
            if lock == NO_LOCK:
                return
        else:
            lock = option

        try:
            if lock == CHILD_LOCK:
                await self._connection.set_child_lock(enabled)
            else:
                await self._connection.set_commercial_lock(enabled)
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="set_lock_failed"
            ) from err

        await self.coordinator.async_refresh()
        if not self.coordinator.last_update_success:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="read_lock_failed"
            )
        if self.current_option != option:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="lock_not_confirmed"
            )
