"""Tessie parent entity class."""

from abc import abstractmethod
import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from inspect import isawaitable
import time
from typing import TYPE_CHECKING, Any, override

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, STREAM_DISCONNECT_GRACE_PERIOD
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
            response = await handle_command(command)
            if isinstance(response, dict) and response.get("result") is False:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_failed",
                    translation_placeholders={
                        "message": response.get("reason", "unknown")
                    },
                )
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
    _poll_unsub: CALLBACK_TYPE | None = None
    _poll_received: bool = False
    _live_updates = 0
    _last_live_update_at: float = 0.0
    _undated_live_update: bool = False
    _last_stream_valid: bool = True
    _last_stream_value: Any = None
    _last_command_at: float = 0.0
    _command_pending: bool = False
    _in_flight_snapshot_ts_ms: float = 0.0
    _last_stream_ts_ms: float = 0.0
    _last_snapshot_ts_ms: float = 0.0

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
        self._command_lock = asyncio.Lock()
        self.stream_vehicle = vehicle.stream_vehicle
        self.api = vehicle.api
        self.vin = vehicle.vin
        self._session = vehicle.data_coordinator.session
        self._api_key = vehicle.data_coordinator.api_key
        self.key = key
        self.data_key = data_key or key
        self._record_snapshot_timestamp(vehicle.data_coordinator.data)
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
        self.async_on_remove(self._stop_polling)
        self.async_on_remove(
            lambda: self.vehicle.data_coordinator.async_cancel_snapshot(
                self._handle_manual_refresh
            )
        )
        self._handle_connection(self.stream_vehicle.connected)

    async def async_update(self) -> None:
        """Refresh the lock from cached state on a manual entity update."""
        if self.enabled:
            await self.vehicle.data_coordinator.async_request_snapshot(
                self._handle_manual_refresh
            )

    @callback
    def _handle_manual_refresh(self) -> None:
        """Use the requested snapshot unless the polling listener already handles it."""
        coordinator = self.vehicle.data_coordinator
        if (
            self.hass is not None
            and self.enabled
            and coordinator.last_update_success
            and (self.stream_vehicle.connected or self._disconnect_unsub is not None)
        ):
            self._handle_rehydrate(
                coordinator.data, coordinator.last_refresh_started_at
            )

    def _frame_timestamp_ms(self) -> float | None:
        """Return the vehicle event timestamp (epoch ms) from current frame metadata."""
        metadata = self.stream_vehicle.last_metadata
        if not metadata:
            return None
        created_at = metadata.get("createdAt")
        if not isinstance(created_at, str):
            return None
        parsed = dt_util.parse_datetime(created_at)
        return (
            None
            if parsed is None or parsed.tzinfo is None
            else parsed.timestamp() * 1000
        )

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

    def _usable_snapshot_timestamp_ms(self, data: dict[str, Any]) -> float:
        """Return the snapshot timestamp only if the field has a usable value."""
        if self._parse_value(data.get(self.data_key)) is None:
            return 0.0
        return self._snapshot_timestamp_ms(data) or 0.0

    def _record_snapshot_timestamp(self, data: dict[str, Any]) -> None:
        """Remember the latest usable snapshot."""
        self._last_snapshot_ts_ms = max(
            self._last_snapshot_ts_ms, self._usable_snapshot_timestamp_ms(data)
        )

    def _parse_value(self, value: Any) -> Any:
        """Parse and validate a raw telemetry or snapshot value."""
        return value

    def _listen_field(
        self,
        field_name: str,
        handler: Callable[[Any], None],
    ) -> None:
        """Subscribe to a telemetry field and order updates by source timestamp."""

        @callback
        def _wrapped(value: Any) -> None:
            metadata = self.stream_vehicle.last_metadata
            is_resend = bool(metadata and metadata.get("isResend"))
            frame_ts = self._frame_timestamp_ms()
            last_vehicle_ts = max(
                self._last_stream_ts_ms,
                self._last_snapshot_ts_ms,
                self._in_flight_snapshot_ts_ms,
            )
            if is_resend and self._undated_live_update:
                return
            if (
                is_resend
                and frame_ts is None
                and (
                    self._command_pending
                    or last_vehicle_ts > 0
                    or self._last_live_update_at > 0
                )
            ):
                return
            if (
                frame_ts is not None
                and last_vehicle_ts > 0
                and (
                    frame_ts < last_vehicle_ts
                    or (self._command_pending and frame_ts <= last_vehicle_ts)
                )
            ):
                return
            parsed = self._parse_value(value)
            if parsed is not None:
                if not is_resend:
                    self._live_updates += 1
                    self._last_live_update_at = time.monotonic()
                    self._undated_live_update = frame_ts is None
                self._last_stream_valid = True
                self._command_pending = False
                if frame_ts is not None:
                    self._last_stream_value = parsed
                    self._last_stream_ts_ms = frame_ts
            else:
                self._last_stream_valid = False
            if not is_resend:
                self._attr_available = True
            handler(parsed)
            if (
                parsed is not None
                and not is_resend
                and self.vehicle.on_live_update is not None
            ):
                self.vehicle.on_live_update()

        self.async_on_remove(self.stream_vehicle.listen_field(field_name, _wrapped))

    @callback
    def _apply_snapshot(self, data: dict[str, Any]) -> None:
        """Hydrate entity state from a /state snapshot."""

    @callback
    def _restore_available(self) -> None:
        """Restore entity availability if currently marked unavailable."""
        if not self._attr_available:
            self._attr_available = True
            self.async_write_ha_state()

    @callback
    def _handle_rehydrate(self, data: dict[str, Any], connected_at: float) -> bool:
        """Rehydrate from /state unless a fresher update arrived; return True when done."""
        snapshot_ts = self._snapshot_timestamp_ms(data)
        parsed_value = self._parse_value(data.get(self.data_key))
        if (
            self._command_pending
            and self.vehicle.data_coordinator.last_refresh_started_at
            < self._last_command_at
        ):
            if parsed_value is not None and snapshot_ts is not None:
                self._last_snapshot_ts_ms = max(self._last_snapshot_ts_ms, snapshot_ts)
            return False
        has_live_update = (
            not self._command_pending
            and self._last_live_update_at >= connected_at
            and self._last_stream_valid
        )
        if parsed_value is None:
            return has_live_update
        last_vehicle_ts = max(self._last_stream_ts_ms, self._last_snapshot_ts_ms)
        if has_live_update and (
            snapshot_ts is None
            or self._undated_live_update
            or (self._last_stream_ts_ms > 0 and snapshot_ts <= self._last_stream_ts_ms)
        ):
            self._restore_available()
            return True
        if snapshot_ts is None:
            if last_vehicle_ts > 0 or self._command_pending:
                return False
        elif (
            (
                self._command_pending
                and last_vehicle_ts > 0
                and snapshot_ts <= last_vehicle_ts
            )
            or (self._last_stream_ts_ms > 0 and snapshot_ts < self._last_stream_ts_ms)
            or (
                self._last_snapshot_ts_ms > 0
                and snapshot_ts < self._last_snapshot_ts_ms
            )
        ):
            return False
        # A matching snapshot can fill a gap left by a partial fallback poll.
        elif (
            0 < self._last_stream_ts_ms == snapshot_ts
            and self._last_stream_valid
            and (self._undated_live_update or parsed_value != self._last_stream_value)
        ):
            # During fallback the next poll is automatic. On reconnect we need a retry.
            if self.stream_vehicle.connected and self.state is None:
                return False
            self._restore_available()
            return True
        self._apply_snapshot(data)
        self._last_stream_valid = True
        self._command_pending = False
        self._attr_available = True
        if snapshot_ts is not None:
            self._undated_live_update = False
            if snapshot_ts == self._last_stream_ts_ms:
                self._last_stream_value = parsed_value
            self._last_snapshot_ts_ms = max(self._last_snapshot_ts_ms, snapshot_ts)
        self.async_write_ha_state()
        return True

    @callback
    def _stop_polling(self) -> None:
        """Stop consuming coordinator updates when telemetry resumes."""
        if self._poll_unsub is not None:
            self._poll_unsub()
            self._poll_unsub = None
        if self._disconnect_unsub is not None:
            self._disconnect_unsub()
            self._disconnect_unsub = None

    @callback
    def _handle_connection(self, connected: bool) -> None:
        """Update availability on stream connection changes with a grace period."""
        if connected:
            self._stop_polling()
            return

        if self._poll_unsub is None and not self.hass.is_stopping:
            self._poll_received = False
            self._poll_unsub = self.vehicle.data_coordinator.async_add_listener(
                self._handle_poll
            )
            self._disconnect_unsub = async_call_later(
                self.hass,
                STREAM_DISCONNECT_GRACE_PERIOD,
                self._start_polling,
            )

    @callback
    def _start_polling(self, _now: datetime) -> None:
        """Use the latest poll received during the outage once the grace period ends."""
        self._disconnect_unsub = None
        if not self.hass.is_stopping:
            self._apply_poll()

    @callback
    def _handle_poll(self) -> None:
        """Track shared vehicle polls while the stream is disconnected."""
        self._poll_received = True
        if self._disconnect_unsub is None:
            self._apply_poll()

    @callback
    def _apply_poll(self) -> None:
        """Accept only usable snapshots at least as recent as the last observation."""
        coordinator = self.vehicle.data_coordinator
        if self._poll_received and coordinator.last_update_success:
            if self._handle_rehydrate(coordinator.data, time.monotonic()):
                return
            # A successful command is better evidence than an old or missing field.
            if self._command_pending:
                self._restore_available()
                return
            snapshot_ts = self._snapshot_timestamp_ms(coordinator.data)
            last_vehicle_ts = max(self._last_stream_ts_ms, self._last_snapshot_ts_ms)
            if self._parse_value(coordinator.data.get(self.data_key)) is None and (
                snapshot_ts is None or snapshot_ts >= last_vehicle_ts
            ):
                # The poll succeeded but did not report this field.
                self._apply_snapshot(coordinator.data)
                self._attr_available = True
                self.async_write_ha_state()
                return
        if self._attr_available:
            self._attr_available = False
            self.async_write_ha_state()

    @callback
    def _handle_command_refresh(self) -> None:
        """Ignore cached repeats of a poll that overlapped the command."""
        if self._command_pending and self.vehicle.data_coordinator.last_update_success:
            self._record_snapshot_timestamp(self.vehicle.data_coordinator.data)

    async def run(
        self,
        command: Callable[..., Awaitable[dict[str, Any]]],
        **kargs: Any,
    ) -> bool:
        """Run commands in order and preserve live telemetry."""
        async with self._command_lock:
            live_before = self._live_updates
            coordinator = self.vehicle.data_coordinator
            data_before = coordinator.data
            self._in_flight_snapshot_ts_ms = self._usable_snapshot_timestamp_ms(
                data_before
            )
            try:
                await handle_legacy_command(
                    command(
                        session=self._session,
                        vin=self.vin,
                        api_key=self._api_key,
                        **kargs,
                    ),
                    name=getattr(self, "name", self.entity_id),
                )
                self._last_snapshot_ts_ms = max(
                    self._last_snapshot_ts_ms, self._in_flight_snapshot_ts_ms
                )
            finally:
                self._in_flight_snapshot_ts_ms = 0.0
            if self._live_updates != live_before:
                return False
            if coordinator.data is not data_before:
                self._record_snapshot_timestamp(coordinator.data)
            self._last_command_at = time.monotonic()
            self._command_pending = True
            self._last_stream_valid = True
            coordinator.async_on_refresh_finished(self._handle_command_refresh)
            return True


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
