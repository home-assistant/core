"""Support for Mill local heater locks."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast, override

from aiohttp import ClientError
from mill_local import Mill as MillLocal

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONNECTION_TYPE, DOMAIN, LOCAL, MANUFACTURER
from .coordinator import MillConfigEntry, MillDataUpdateCoordinator

PARALLEL_UPDATES = 1
LOCK_STATES = ("No lock", "Child lock", "Commercial lock")


@dataclass(frozen=True, kw_only=True)
class MillSwitchEntityDescription(SwitchEntityDescription):
    """Describe a Mill lock setting."""

    active_state: str
    set_fn: Callable[[MillLocal, bool], Awaitable[None]]


SWITCHES = (
    MillSwitchEntityDescription(
        key="child_lock",
        translation_key="child_lock",
        active_state="Child lock",
        set_fn=lambda connection, value: connection.set_child_lock(value),
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
    MillSwitchEntityDescription(
        key="commercial_lock",
        translation_key="commercial_lock",
        active_state="Commercial lock",
        set_fn=lambda connection, value: connection.set_commercial_lock(value),
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up local lock switches when the device reports lock support."""
    if entry.data.get(CONNECTION_TYPE) != LOCAL:
        return
    coordinator = entry.runtime_data
    connection = cast(MillLocal, coordinator.mill_data_connection)
    if connection.mac_address and coordinator.data.get("lock_active") in LOCK_STATES:
        async_add_entities(
            MillLockSwitch(coordinator, connection, description)
            for description in SWITCHES
        )


class MillLockSwitch(CoordinatorEntity[MillDataUpdateCoordinator], SwitchEntity):
    """Represent a lock setting from the shared control-status poll."""

    entity_description: MillSwitchEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MillDataUpdateCoordinator,
        connection: MillLocal,
        description: MillSwitchEntityDescription,
    ) -> None:
        """Initialize the lock switch."""
        super().__init__(coordinator)
        self.entity_description = description
        self._connection = connection
        self._attr_unique_id = f"{connection.mac_address}_{description.key}"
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
    def available(self) -> bool:
        """Return whether the device reports a known lock state."""
        return (
            super().available
            and self.coordinator.data.get("lock_active") in LOCK_STATES
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return whether this lock is active."""
        return (
            self.coordinator.data.get("lock_active")
            == self.entity_description.active_state
        )

    async def _async_set_lock(self, enabled: bool) -> None:
        """Set the lock and confirm its state."""
        try:
            await self.entity_description.set_fn(self._connection, enabled)
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="set_lock_failed"
            ) from err
        # A debounced request can leave the pre-write lock state in the coordinator.
        await self.coordinator.async_refresh()
        if not self.available or self.is_on != enabled:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="lock_not_confirmed"
            )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the lock."""
        await self._async_set_lock(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the lock."""
        await self._async_set_lock(False)
