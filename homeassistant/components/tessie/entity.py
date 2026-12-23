"""Tessie parent entity class."""

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from datetime import datetime
from inspect import isawaitable
import time
from typing import TYPE_CHECKING, Any, override

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import (
    TessieEnergyHistoryCoordinator,
    TessieEnergySiteInfoCoordinator,
    TessieEnergySiteLiveCoordinator,
    TessieStateUpdateCoordinator,
)
from .helpers import handle_command, handle_legacy_command
from .models import TessieEnergyData, TessieVehicleData


class TessieBaseEntity(
    CoordinatorEntity[
        TessieStateUpdateCoordinator
        | TessieEnergySiteInfoCoordinator
        | TessieEnergySiteLiveCoordinator
        | TessieEnergyHistoryCoordinator
    ]
):
    """Parent class for Tessie entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TessieStateUpdateCoordinator
        | TessieEnergySiteInfoCoordinator
        | TessieEnergySiteLiveCoordinator
        | TessieEnergyHistoryCoordinator,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Tessie entity."""

        self.key = key
        self.data_key = data_key or key
        self._attr_translation_key = key
        super().__init__(coordinator)
        self._async_update_attrs()

    @property
    def _value(self) -> Any:
        """Return value from coordinator data."""
        return self.coordinator.data.get(self.data_key)

    def get(self, key: str | None = None, default: Any | None = None) -> Any:
        """Return a specific value from coordinator data."""
        return self.coordinator.data.get(key or self.data_key, default)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._async_update_attrs()
        super()._handle_coordinator_update()

    @abstractmethod
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""


class TessieEntity(TessieBaseEntity):
    """Parent class for Tessie vehicle entities."""

    def __init__(
        self,
        vehicle: TessieVehicleData,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Tessie vehicle entity."""
        self.api = vehicle.api
        self.vin = vehicle.vin
        self._session = vehicle.data_coordinator.session
        self._api_key = vehicle.data_coordinator.api_key
        self._attr_unique_id = f"{vehicle.vin}-{key}"
        self._attr_device_info = vehicle.device

        super().__init__(vehicle.data_coordinator, key, data_key)

    def set(self, *args: Any) -> None:
        """Set a value in coordinator data."""
        for key, value in args:
            self.coordinator.data[key] = value
        self.async_write_ha_state()

    async def run(
        self,
        command: Callable[..., Awaitable[dict[str, Any]]] | Awaitable[dict[str, Any]],
        **kargs: Any,
    ) -> None:
        """Run a legacy tessie_api command function or awaitable Vehicle command."""
        if isawaitable(command):
            await handle_command(command)
            return

        await handle_legacy_command(
            command(
                session=self._session,
                vin=self.vin,
                api_key=self._api_key,
                **kargs,
            ),
            name=getattr(self, "name", self.entity_id),
        )

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""
        # Not used in this class yet


def stream_float(value: Any) -> float | None:
    """Coerce a Fleet Telemetry numeric or stringValue payload to float."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def stream_int(value: Any) -> int | None:
    """Coerce a Fleet Telemetry numeric or stringValue payload to int."""
    number = stream_float(value)
    return None if number is None else int(number)


STREAM_DISCONNECT_GRACE_PERIOD = 60
_STATE_SECTIONS = (
    "vehicle_state",
    "charge_state",
    "climate_state",
    "drive_state",
)


class TessieStreamEntity(Entity):
    """Parent class for Tessie Fleet Telemetry streaming vehicle entities."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _disconnect_unsub: CALLBACK_TYPE | None = None
    _last_update_at: float = 0.0
    _last_stream_ts_ms: float = 0.0
    _last_command_ts_ms: float = 0.0

    def __init__(
        self,
        vehicle: TessieVehicleData,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Tessie streaming vehicle entity."""
        if TYPE_CHECKING:
            assert vehicle.stream_vehicle is not None
        self.vehicle = vehicle
        self.stream_vehicle = vehicle.stream_vehicle
        self.api = vehicle.api
        self.vin = vehicle.vin
        self._session = vehicle.data_coordinator.session
        self._api_key = vehicle.data_coordinator.api_key
        self._initial_data = vehicle.data_coordinator.data
        self.key = key
        self.data_key = data_key or key
        self._attr_translation_key = key
        self._attr_unique_id = f"{vehicle.vin}-{key}"
        self._attr_device_info = vehicle.device

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to stream connection state changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.stream_vehicle.listen_connection(self._handle_connection)
        )
        self.async_on_remove(
            self.vehicle.add_rehydrate_listener(self._handle_rehydrate)
        )
        self.async_on_remove(self._cancel_disconnect_timer)
        self._handle_connection(self.stream_vehicle.connected)

    def _frame_timestamp_ms(self) -> float | None:
        """Return the vehicle event timestamp (epoch ms) from current frame metadata."""
        metadata = self.stream_vehicle.last_metadata
        if not metadata:
            return None
        created_at = metadata.get("createdAt")
        if not isinstance(created_at, str):
            return None
        parsed = dt_util.parse_datetime(created_at)
        return None if parsed is None else parsed.timestamp() * 1000

    def _record_command_update(self) -> None:
        """Record timestamps for an optimistic command completion."""
        self._last_update_at = time.monotonic()
        self._last_command_ts_ms = time.time() * 1000

    def _snapshot_timestamp_ms(self, data: dict[str, Any]) -> float | None:
        """Return the epoch-ms timestamp for this entity's section in a /state snapshot."""
        for section in _STATE_SECTIONS:
            if self.data_key.startswith(f"{section}_"):
                ts = data.get(f"{section}_timestamp")
                return float(ts) if isinstance(ts, (int, float)) else None
        timestamps = [
            float(ts)
            for section in _STATE_SECTIONS
            if isinstance(ts := data.get(f"{section}_timestamp"), (int, float))
        ]
        return max(timestamps) if timestamps else None

    def _listen_field(self, field_name: str, handler: Callable[[Any], None]) -> None:
        """Subscribe to a telemetry field and order updates by source timestamp."""

        @callback
        def _wrapped(value: Any) -> None:
            frame_ts = self._frame_timestamp_ms()
            if (
                frame_ts is not None
                and self._last_stream_ts_ms > 0
                and frame_ts < self._last_stream_ts_ms
            ):
                return
            self._last_update_at = time.monotonic()
            self._last_stream_ts_ms = (
                frame_ts if frame_ts is not None else time.time() * 1000
            )
            handler(value)

        self.async_on_remove(self.stream_vehicle.listen_field(field_name, _wrapped))

    @callback
    def _apply_snapshot(self, data: dict[str, Any]) -> None:
        """Hydrate entity state from a /state snapshot."""

    @callback
    def _handle_rehydrate(self, data: dict[str, Any], connected_at: float) -> bool:
        """Rehydrate from /state unless a fresher update arrived; return True when done."""
        if self._last_update_at >= connected_at:
            return True
        if self.data_key not in data:
            return True
        snapshot_ts = self._snapshot_timestamp_ms(data)
        last_ts = max(self._last_stream_ts_ms, self._last_command_ts_ms)
        if last_ts > 0 and snapshot_ts is not None and snapshot_ts <= last_ts:
            return False
        self._initial_data = data
        self._apply_snapshot(data)
        if snapshot_ts is not None:
            self._last_stream_ts_ms = max(self._last_stream_ts_ms, snapshot_ts)
        self.async_write_ha_state()
        return True

    @callback
    def _cancel_disconnect_timer(self) -> None:
        """Cancel any pending disconnect grace-period timer."""
        if self._disconnect_unsub is not None:
            self._disconnect_unsub()
            self._disconnect_unsub = None

    @callback
    def _handle_connection(self, connected: bool) -> None:
        """Update availability on stream connection changes with a grace period."""
        if connected:
            self._cancel_disconnect_timer()
            if not self._attr_available:
                self._attr_available = True
                self.async_write_ha_state()
            return

        if self._disconnect_unsub is None:
            self._disconnect_unsub = async_call_later(
                self.hass,
                STREAM_DISCONNECT_GRACE_PERIOD,
                self._mark_unavailable,
            )

    @callback
    def _mark_unavailable(self, _now: datetime) -> None:
        """Mark the entity unavailable after the disconnect grace period expires."""
        self._disconnect_unsub = None
        self._attr_available = False
        self.async_write_ha_state()

    def get_initial(self, key: str | None = None, default: Any = None) -> Any:
        """Return an initial value from the startup /state snapshot."""
        return self._initial_data.get(key or self.data_key, default)

    async def run(
        self,
        command: Callable[..., Awaitable[dict[str, Any]]] | Awaitable[dict[str, Any]],
        **kargs: Any,
    ) -> None:
        """Run a legacy tessie_api command function or awaitable Vehicle command."""
        if isawaitable(command):
            await handle_command(command)
            self._record_command_update()
            return

        await handle_legacy_command(
            command(
                session=self._session,
                vin=self.vin,
                api_key=self._api_key,
                **kargs,
            ),
            name=getattr(self, "name", self.entity_id),
        )
        self._record_command_update()


class TessieEnergyEntity(TessieBaseEntity):
    """Parent class for Tessie energy site entities."""

    def __init__(
        self,
        data: TessieEnergyData,
        coordinator: TessieEnergySiteInfoCoordinator | TessieEnergySiteLiveCoordinator,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Tessie energy site entity."""
        self.api = data.api
        self._attr_unique_id = f"{data.id}-{key}"
        self._attr_device_info = data.device

        super().__init__(coordinator, key, data_key)


class TessieEnergyHistoryEntity(TessieBaseEntity):
    """Parent class for Tessie energy site history entities."""

    def __init__(
        self,
        data: TessieEnergyData,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Tessie energy history entity."""
        self.api = data.api
        self._attr_unique_id = f"{data.id}-{key}"
        self._attr_device_info = data.device
        assert data.history_coordinator
        super().__init__(data.history_coordinator, key, data_key)


class TessieWallConnectorEntity(TessieBaseEntity):
    """Parent class for Tessie wall connector entities."""

    def __init__(
        self,
        data: TessieEnergyData,
        din: str,
        key: str,
        data_key: str | None = None,
    ) -> None:
        """Initialize common aspects of a Teslemetry entity."""
        self.din = din
        self._attr_unique_id = f"{data.id}-{din}-{key}"
        assert data.live_coordinator
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, din)},
            manufacturer="Tesla",
            name="Wall Connector",
            via_device_id=dr.async_get_device_id_by_identifier(
                data.live_coordinator.hass,
                (DOMAIN, str(data.id)),
                config_entry_id=data.live_coordinator.config_entry.entry_id,
            ),
            serial_number=din.rsplit("-", maxsplit=1)[-1],
        )
        super().__init__(data.live_coordinator, key, data_key)

    @property
    @override
    def _value(self) -> int:
        """Return a specific wall connector value from coordinator data."""
        return (
            self.coordinator.data.get("wall_connectors", {})
            .get(self.din, {})
            .get(self.key)
        )
