"""DataUpdateCoordinator for the BSB-LAN integration."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, override

from bsblan import (
    BSBLAN,
    BSBLANAuthError,
    BSBLANConnectionError,
    BSBLANError,
    BSBLANMalformedResponseError,
    BSBLANScheduleProbeError,
    HotWaterConfig,
    HotWaterState,
    ScheduleSnapshot,
    Sensor,
    State,
    StaticState,
)

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER, SCAN_INTERVAL_FAST, SCAN_INTERVAL_SLOW

if TYPE_CHECKING:
    from . import BSBLanConfigEntry

# Filter lists for optimized API calls - only fetch parameters we actually use
# This significantly reduces response time (~0.2s per parameter saved)
STATE_INCLUDE = [
    "current_temperature",
    "target_temperature",
    "current_setpoint",
    "hvac_mode",
    "hvac_action",
]
SENSOR_INCLUDE = ["outside_temperature", "total_energy"]
DHW_STATE_INCLUDE = [
    "operating_mode",
    "nominal_setpoint",
    "dhw_current_setpoint",
    "dhw_actual_value_top_temperature",
]
DHW_CONFIG_INCLUDE = ["reduced_setpoint", "nominal_setpoint_max"]
HEATING_CONFIG_INCLUDE = ["temp_reduced_setpoint"]


@dataclass
class BSBLanFastData:
    """BSBLan fast-polling data."""

    states: dict[int, State]
    sensor: Sensor
    dhw: HotWaterState | None = None


@dataclass
class BSBLanSlowData:
    """BSBLan slow-polling data."""

    dhw_config: HotWaterConfig | None = None
    dhw_schedule: ScheduleSnapshot | None = None
    heating_config: dict[int, StaticState] = field(default_factory=dict)
    heating_schedule: dict[int, ScheduleSnapshot] = field(default_factory=dict)


class BSBLanCoordinator[T](DataUpdateCoordinator[T]):
    """Base BSB-LAN coordinator."""

    config_entry: BSBLanConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BSBLanConfigEntry,
        client: BSBLAN,
        name: str,
        update_interval: timedelta,
    ) -> None:
        """Initialize the BSB-LAN coordinator."""
        super().__init__(
            hass,
            logger=LOGGER,
            config_entry=config_entry,
            name=name,
            update_interval=update_interval,
        )
        self.client = client


class BSBLanFastCoordinator(BSBLanCoordinator[BSBLanFastData]):
    """The BSB-LAN fast update coordinator for frequently changing data."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BSBLanConfigEntry,
        client: BSBLAN,
        circuits: list[int],
    ) -> None:
        """Initialize the BSB-LAN fast coordinator."""
        super().__init__(
            hass,
            config_entry,
            client,
            name=f"{DOMAIN}_fast_{config_entry.data[CONF_HOST]}",
            update_interval=SCAN_INTERVAL_FAST,
        )
        self.circuits: list[int] = circuits
        # Serializes full polls and re-reads after a write, so a poll that
        # started before a write cannot publish its older values afterwards
        self._read_lock = asyncio.Lock()

    @override
    async def _async_update_data(self) -> BSBLanFastData:
        """Fetch fast-changing data from the BSB-LAN device."""
        async with self._read_lock:
            return await self._async_fetch_data()

    async def _async_fetch_data(self) -> BSBLanFastData:
        """Read every circuit, the sensors and the hot water state."""
        states: dict[int, State] = {}
        host = self.config_entry.data[CONF_HOST]
        try:
            # Use include filtering to only fetch parameters we actually use.
            # BSB-LAN is a serial bus — it processes one parameter at a time,
            # so concurrent requests offer no speed benefit over sequential.
            for circuit in self.circuits:
                try:
                    states[circuit] = await self.client.state(
                        include=STATE_INCLUDE, circuit=circuit
                    )
                except BSBLANAuthError, BSBLANConnectionError:
                    raise
                except BSBLANError as err:
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="coordinator_state_error",
                        translation_placeholders={
                            "host": host,
                            "circuit": str(circuit),
                        },
                    ) from err
            try:
                sensor = await self.client.sensor(include=SENSOR_INCLUDE)
            except BSBLANAuthError, BSBLANConnectionError:
                raise
            except BSBLANMalformedResponseError as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="coordinator_sensor_error",
                    translation_placeholders={"host": host},
                ) from err
            except BSBLANError:
                sensor = data.sensor if (data := self.data_or_none) else Sensor()
                LOGGER.debug("Sensor data not available on device at %s", host)

        except BSBLANAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="coordinator_auth_error",
            ) from err
        except BSBLANConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="coordinator_connection_error",
                translation_placeholders={"host": host},
            ) from err

        # Fetch DHW state separately - device may not support hot water
        dhw: HotWaterState | None = None
        try:
            dhw = await self.client.hot_water_state(include=DHW_STATE_INCLUDE)
        except BSBLANError:
            # Preserve last known DHW state if available (entity may depend on it)
            if data := self.data_or_none:
                dhw = data.dhw
            LOGGER.debug(
                "DHW (Domestic Hot Water) state not available on device at %s",
                self.config_entry.data[CONF_HOST],
            )

        return BSBLanFastData(
            states=states,
            sensor=sensor,
            dhw=dhw,
        )

    async def async_refresh_circuit(self, circuit: int) -> None:
        """Re-read a single circuit after a write.

        Much faster than a full refresh, which reads every circuit, the
        sensors and the hot water state one parameter at a time. If the read
        fails, the next scheduled refresh catches up.
        """
        async with self._read_lock:
            try:
                state = await self.client.state(include=STATE_INCLUDE, circuit=circuit)
            except (BSBLANError, TimeoutError) as err:
                LOGGER.debug(
                    "Failed to re-read circuit %d after a write: %s", circuit, err
                )
                return
            self._async_publish(
                replace(self.data, states={**self.data.states, circuit: state})
            )

    async def async_refresh_hot_water(self) -> None:
        """Re-read the hot water state after a write."""
        async with self._read_lock:
            try:
                dhw = await self.client.hot_water_state(include=DHW_STATE_INCLUDE)
            except (BSBLANError, TimeoutError) as err:
                LOGGER.debug("Failed to re-read hot water state after a write: %s", err)
                return
            self._async_publish(replace(self.data, dhw=dhw))

    @callback
    def _async_publish(self, data: BSBLanFastData) -> None:
        """Publish partially refreshed data.

        Unlike async_set_updated_data, this keeps the next full poll on
        schedule, so frequent writes cannot postpone it.
        """
        self.data = data
        self.async_update_listeners()


class BSBLanSlowCoordinator(BSBLanCoordinator[BSBLanSlowData]):
    """The BSB-LAN slow update coordinator for infrequently changing data."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BSBLanConfigEntry,
        client: BSBLAN,
        circuits: list[int],
    ) -> None:
        """Initialize the BSB-LAN slow coordinator."""
        super().__init__(
            hass,
            config_entry,
            client,
            name=f"{DOMAIN}_slow_{config_entry.data[CONF_HOST]}",
            update_interval=SCAN_INTERVAL_SLOW,
        )
        self.circuits: list[int] = circuits
        self._dhw_schedule_refresh_pending = True
        self._dhw_schedule_refresh_generation = 0
        self._heating_schedule_refresh_pending = set(circuits)
        self._heating_schedule_refresh_generations = dict.fromkeys(circuits, 0)

    @override
    async def _async_update_data(self) -> BSBLanSlowData:
        """Fetch slow-changing data from the BSB-LAN device.

        Only the DHW and heating circuit config are polled here. Schedules
        change rarely and are refreshed separately (on startup and after a
        write) to avoid extra serial-bus traffic on every interval, so they
        are carried over from the previous update.
        """
        previous = self.data_or_none or BSBLanSlowData()
        dhw_config: HotWaterConfig | None
        try:
            dhw_config = await self.client.hot_water_config(include=DHW_CONFIG_INCLUDE)
        except (BSBLANConnectionError, BSBLANAuthError) as err:
            LOGGER.debug(
                "Failed to fetch DHW config from %s: %s",
                self.config_entry.data[CONF_HOST],
                err,
            )
            dhw_config = previous.dhw_config
        except BSBLANError, AttributeError, TimeoutError:
            LOGGER.debug(
                "DHW (Domestic Hot Water) not available on device at %s",
                self.config_entry.data[CONF_HOST],
            )
            dhw_config = previous.dhw_config

        heating_config = dict(previous.heating_config)
        for circuit in self.circuits:
            try:
                heating_config[circuit] = await self.client.static_values(
                    include=HEATING_CONFIG_INCLUDE, circuit=circuit
                )
            except (BSBLANError, TimeoutError) as err:
                LOGGER.debug(
                    "Failed to fetch heating config for circuit %d from %s: %s",
                    circuit,
                    self.config_entry.data[CONF_HOST],
                    err,
                )

        dhw_schedule = previous.dhw_schedule
        if self._dhw_schedule_refresh_pending:
            refresh_generation = self._dhw_schedule_refresh_generation
            refreshed_schedule, retryable = await self._async_fetch_dhw_schedule()
            if refreshed_schedule is not None:
                dhw_schedule = refreshed_schedule
                if (
                    refresh_generation == self._dhw_schedule_refresh_generation
                    and not retryable
                ):
                    self._dhw_schedule_refresh_pending = False
            elif (
                refresh_generation == self._dhw_schedule_refresh_generation
                and not retryable
            ):
                self._dhw_schedule_refresh_pending = False

        heating_schedule = dict(previous.heating_schedule)
        for circuit in self._heating_schedule_refresh_pending.copy():
            refresh_generation = self._heating_schedule_refresh_generations[circuit]
            (
                refreshed_heating_schedule,
                retryable,
            ) = await self._async_fetch_heating_schedule(circuit)
            if refreshed_heating_schedule is not None:
                heating_schedule[circuit] = refreshed_heating_schedule
                if (
                    refresh_generation
                    == self._heating_schedule_refresh_generations[circuit]
                    and not retryable
                ):
                    self._heating_schedule_refresh_pending.discard(circuit)
            elif (
                refresh_generation
                == self._heating_schedule_refresh_generations[circuit]
                and not retryable
            ):
                self._heating_schedule_refresh_pending.discard(circuit)

        return BSBLanSlowData(
            dhw_config=dhw_config,
            dhw_schedule=dhw_schedule,
            heating_config=heating_config,
            heating_schedule=heating_schedule,
        )

    async def async_refresh_schedule_after_write(self) -> None:
        """Refresh slow data after a successful schedule write."""
        self._dhw_schedule_refresh_pending = True
        self._dhw_schedule_refresh_generation += 1
        await self.async_refresh()

    async def async_refresh_heating_schedule_after_write(self, circuit: int) -> None:
        """Refresh a heating schedule after a successful write."""
        self._heating_schedule_refresh_pending.add(circuit)
        self._heating_schedule_refresh_generations[circuit] += 1
        await self.async_refresh()

    async def _async_fetch_dhw_schedule(
        self,
    ) -> tuple[ScheduleSnapshot | None, bool]:
        """Fetch the DHW schedule, returning None if unavailable."""
        try:
            snapshot = await self.client.hot_water_schedule()
        except (
            BSBLANConnectionError,
            BSBLANAuthError,
            BSBLANMalformedResponseError,
            BSBLANScheduleProbeError,
            TimeoutError,
        ):
            LOGGER.debug(
                "DHW schedule not available on device at %s",
                self.config_entry.data[CONF_HOST],
            )
            return None, True
        except BSBLANError, AttributeError:
            LOGGER.debug(
                "DHW schedule not available on device at %s",
                self.config_entry.data[CONF_HOST],
            )
            return None, False
        return snapshot, snapshot.retry_required

    async def _async_fetch_heating_schedule(
        self, circuit: int
    ) -> tuple[ScheduleSnapshot | None, bool]:
        """Fetch a heating schedule, returning None if unavailable."""
        try:
            snapshot = await self.client.heating_schedule(circuit=circuit)
        except (
            BSBLANConnectionError,
            BSBLANAuthError,
            BSBLANMalformedResponseError,
            BSBLANScheduleProbeError,
            TimeoutError,
        ):
            LOGGER.debug(
                "Heating schedule not available for circuit %d on device at %s",
                circuit,
                self.config_entry.data[CONF_HOST],
            )
            return None, True
        except BSBLANError, AttributeError:
            LOGGER.debug(
                "Heating schedule not available for circuit %d on device at %s",
                circuit,
                self.config_entry.data[CONF_HOST],
            )
            return None, False
        return snapshot, snapshot.retry_required
