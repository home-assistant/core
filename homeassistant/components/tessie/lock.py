"""Lock platform for Tessie integration."""

from typing import Any, override

from tessie_api import lock, open_unlock_charge_port, unlock

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TessieConfigEntry
from .const import DOMAIN, TessieChargeCableLockStates
from .entity import TessieEntity, TessieStreamEntity
from .models import TessieVehicleData

PARALLEL_UPDATES = 0

ENGAGED_LATCH_VALUES = frozenset(
    {TessieChargeCableLockStates.ENGAGED, "ChargePortLatchEngaged"}
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TessieConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Tessie lock platform from a config entry."""
    data = entry.runtime_data

    entities: list[LockEntity] = []
    for vehicle in data.vehicles:
        entities.append(
            TessieStreamingLockEntity(vehicle)
            if vehicle.streams_fields("Locked")
            else TessieLockEntity(vehicle)
        )
        entities.append(
            TessieStreamingCableLockEntity(vehicle)
            if vehicle.streams_fields("ChargePortLatch")
            else TessieCableLockEntity(vehicle)
        )

    async_add_entities(entities)


class TessieLockEntity(TessieEntity, LockEntity):
    """Lock entity for Tessie."""

    def __init__(
        self,
        vehicle: TessieVehicleData,
    ) -> None:
        """Initialize the lock."""
        super().__init__(vehicle, "vehicle_state_locked")

    @property
    @override
    def is_locked(self) -> bool | None:
        """Return the state of the Lock."""
        return self._value

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Set new value."""
        await self.run(lock)
        self.set((self.key, True))

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Set new value."""
        await self.run(unlock)
        self.set((self.key, False))


class TessieStreamingLockEntity(TessieStreamEntity, LockEntity):
    """Streaming lock entity for Tessie."""

    def __init__(self, vehicle: TessieVehicleData) -> None:
        """Initialize the streaming lock."""
        super().__init__(vehicle, "vehicle_state_locked")
        self._apply_snapshot(self._initial_data)

    @callback
    @override
    def _apply_snapshot(self, data: dict[str, Any]) -> None:
        """Hydrate lock state from a /state snapshot."""
        self._attr_is_locked = self.get_initial()

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to Locked telemetry updates."""
        await super().async_added_to_hass()
        self._listen_field("Locked", self._handle_locked)

    @callback
    def _handle_locked(self, value: bool | None) -> None:
        """Handle a streamed Locked update."""
        self._attr_is_locked = value
        self.async_write_ha_state()

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the vehicle."""
        await self.run(lock)
        self._attr_is_locked = True
        self.async_write_ha_state()

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the vehicle."""
        await self.run(unlock)
        self._attr_is_locked = False
        self.async_write_ha_state()


class TessieCableLockEntity(TessieEntity, LockEntity):
    """Cable Lock entity for Tessie."""

    def __init__(
        self,
        vehicle: TessieVehicleData,
    ) -> None:
        """Initialize the cable lock."""
        super().__init__(vehicle, "charge_state_charge_port_latch")

    @property
    @override
    def is_locked(self) -> bool | None:
        """Return the state of the Lock."""
        return self._value == TessieChargeCableLockStates.ENGAGED

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Charge cable Lock cannot be manually locked."""
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_cable",
        )

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock charge cable lock."""
        await self.run(open_unlock_charge_port)
        self.set((self.key, TessieChargeCableLockStates.DISENGAGED))


class TessieStreamingCableLockEntity(TessieStreamEntity, LockEntity):
    """Streaming cable lock entity for Tessie."""

    def __init__(self, vehicle: TessieVehicleData) -> None:
        """Initialize the streaming cable lock."""
        super().__init__(vehicle, "charge_state_charge_port_latch")
        self._apply_snapshot(self._initial_data)

    @callback
    @override
    def _apply_snapshot(self, data: dict[str, Any]) -> None:
        """Hydrate cable lock state from a /state snapshot."""
        initial = self.get_initial()
        self._attr_is_locked = (
            None if initial is None else initial in ENGAGED_LATCH_VALUES
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to ChargePortLatch telemetry updates."""
        await super().async_added_to_hass()
        self._listen_field("ChargePortLatch", self._handle_latch)

    @callback
    def _handle_latch(self, value: str | None) -> None:
        """Handle a streamed ChargePortLatch update."""
        self._attr_is_locked = None if value is None else value in ENGAGED_LATCH_VALUES
        self.async_write_ha_state()

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Charge cable Lock cannot be manually locked."""
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_cable",
        )

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock charge cable lock."""
        await self.run(open_unlock_charge_port)
        self._attr_is_locked = False
        self.async_write_ha_state()
