"""Last-known overview metadata.

A new installation has no observations. Local storage cannot recover traffic
that occurred while Home Assistant was offline.
"""

from dataclasses import dataclass
from datetime import datetime
import logging
import math
from typing import TypedDict

from lorawan_connection import GatewayReception, JoinEvent, StatusEvent, UplinkEvent

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)
STORAGE_KEY = "lorawan.metadata"
STORAGE_VERSION = 1
SAVE_DELAY = 120


class ReceptionData(TypedDict):
    """Persisted gateway measurements."""

    gateway_id: str
    rssi: float | None
    snr: float | None


class ObservationData(TypedDict, total=False):
    """An allowlisted observation, never a library event."""

    received_at: str
    receptions: list[ReceptionData]
    battery_level: float | None
    external_power_source: bool | None
    margin: int | None


type DeviceData = dict[str, ObservationData]
type ConnectionData = dict[str, DeviceData]
type MetadataData = dict[str, ConnectionData]


@dataclass(frozen=True)
class UplinkObservation:
    """Uplink radio metadata without application bytes."""

    received_at: datetime
    receptions: tuple[GatewayReception, ...]

    @classmethod
    def from_event(cls, event: UplinkEvent) -> UplinkObservation:
        """Discard payload and application fields at the boundary."""
        return cls(event.received_at, event.receptions)

    def as_dict(self) -> ObservationData:
        """Return the storage projection."""
        return {
            "received_at": self.received_at.isoformat(),
            "receptions": [
                {"gateway_id": item.gateway_id, "rssi": item.rssi, "snr": item.snr}
                for item in self.receptions
            ],
        }


@dataclass(frozen=True)
class JoinObservation:
    """Join time without session details."""

    received_at: datetime

    @classmethod
    def from_event(cls, event: JoinEvent) -> JoinObservation:
        """Discard the device address."""
        return cls(event.received_at)

    def as_dict(self) -> ObservationData:
        """Return the storage projection."""
        return {"received_at": self.received_at.isoformat()}


@dataclass(frozen=True)
class StatusObservation:
    """Status values with unknown values preserved."""

    received_at: datetime
    battery_level: float | None
    external_power_source: bool | None
    margin: int | None

    @classmethod
    def from_event(cls, event: StatusEvent) -> StatusObservation:
        """Project the values exposed by the overview."""
        return cls(
            event.received_at,
            None
            if event.battery_level_unavailable or event.external_power_source
            else event.battery_level,
            event.external_power_source,
            event.margin,
        )

    def as_dict(self) -> ObservationData:
        """Return the storage projection."""
        return {
            "received_at": self.received_at.isoformat(),
            "battery_level": self.battery_level,
            "external_power_source": self.external_power_source,
            "margin": self.margin,
        }


type Observation = UplinkObservation | JoinObservation | StatusObservation


def _number(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def restore_observation(kind: str, data: object) -> Observation | None:
    """Reject malformed observations independently, without inventing timestamps."""
    if not isinstance(data, dict) or not isinstance(data.get("received_at"), str):
        return None
    try:
        timestamp = dt_util.parse_datetime(data["received_at"])
    except ValueError, OverflowError:
        return None
    if timestamp is None or timestamp.tzinfo is None:
        return None
    if kind == "join":
        return JoinObservation(timestamp)
    if kind == "uplink":
        receptions = data.get("receptions", [])
        if not isinstance(receptions, list):
            return None
        result = []
        for item in receptions:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("gateway_id"), str)
                or not _number(item.get("rssi"))
                or not _number(item.get("snr"))
            ):
                return None
            result.append(
                GatewayReception(item["gateway_id"], item.get("rssi"), item.get("snr"))
            )
        return UplinkObservation(timestamp, tuple(result))
    if kind == "status":
        battery = data.get("battery_level")
        power = data.get("external_power_source")
        margin = data.get("margin")
        if (
            not _number(battery)
            or (power is not None and type(power) is not bool)
            or (margin is not None and type(margin) is not int)
        ):
            return None
        return StatusObservation(timestamp, battery, power, margin)
    return None


class MetadataStore:
    """Own a service-wide cache, scoped first by provider entry then DevEUI.

    Keep this writer alive across transport reloads. Only successful complete
    inventories or permanent config-entry removal prune observations.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the single writer for all provider connections."""
        self._hass = hass
        self._store: Store[MetadataData] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY, private=True
        )
        self.data: MetadataData = {}
        self._pending = False
        self._removed_during_load: set[tuple[str, str]] = set()
        self.loaded = hass.async_create_task(
            self._async_load(), "Load LoRaWAN metadata"
        )

    async def _async_load(self) -> None:
        """Load the snapshot before registrations reconcile their inventories."""
        try:
            stored = await self._store.async_load()
        except HomeAssistantError, NotImplementedError:
            _LOGGER.warning(
                "Unable to restore LoRaWAN overview metadata", exc_info=True
            )
            self._store.make_read_only()
            return
        except KeyError, TypeError, ValueError:
            _LOGGER.warning("Invalid LoRaWAN metadata storage envelope", exc_info=True)
            return
        self._restore(stored)
        self._removed_during_load.clear()

    @callback
    def _restore(self, stored: object) -> None:
        if stored is None:
            return
        if not isinstance(stored, dict):
            _LOGGER.warning("Ignoring invalid LoRaWAN overview metadata")
            return
        for entry_id, devices in stored.items():
            if (
                not isinstance(entry_id, str)
                or self._hass.config_entries.async_get_entry(entry_id) is None
                or not isinstance(devices, dict)
            ):
                continue
            connection = self.data.setdefault(entry_id, {})
            for eui, observations in devices.items():
                if (
                    not isinstance(eui, str)
                    or len(eui) != 16
                    or any(char not in "0123456789abcdef" for char in eui)
                    or not isinstance(observations, dict)
                    or (entry_id, eui) in self._removed_during_load
                ):
                    continue
                for kind, raw in observations.items():
                    if (restored := restore_observation(kind, raw)) is not None:
                        connection.setdefault(eui, {})[kind] = restored.as_dict()
        if self.data != stored:
            self.async_schedule_save()

    @callback
    def async_schedule_save(self) -> None:
        """Batch updates without postponing the deadline on every uplink.

        Store handles graceful final-write flushing; its producer always sees
        the latest snapshot, including changes after the first scheduled save.
        """
        if not self._pending:
            self._pending = True
            self._store.async_delay_save(self._snapshot, SAVE_DELAY)

    @callback
    def _snapshot(self) -> MetadataData:
        self._pending = False
        return self.data

    @callback
    def async_remove_device(self, entry_id: str, eui: str) -> None:
        """Never restore a removed device, even if its identity is reused."""
        if not self.loaded.done():
            self._removed_during_load.add((entry_id, eui))
        if self.data.get(entry_id, {}).pop(eui, None) is not None:
            self.async_schedule_save()

    @callback
    def async_remove_entry(self, entry_id: str) -> None:
        """Forget a permanently removed provider, even when it is unloaded."""
        if self.data.pop(entry_id, None) is not None:
            self.async_schedule_save()
