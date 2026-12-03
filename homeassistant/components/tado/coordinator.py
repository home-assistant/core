"""Coordinator for the Tado integration."""

from datetime import UTC, datetime, time, timedelta
import logging
from typing import Any, override
from zoneinfo import ZoneInfo

from PyTado.interface import Tado
from PyTado.zone import TadoZone
from requests import RequestException

from homeassistant.components.climate import PRESET_AWAY, PRESET_HOME
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FALLBACK,
    CONST_OVERLAY_TADO_DEFAULT,
    DOMAIN,
    INSIDE_TEMPERATURE_MEASUREMENT,
    PRESET_AUTO,
    TEMP_OFFSET,
    TYPE_HEATING,
)

_LOGGER = logging.getLogger(__name__)

MIN_TIME_BETWEEN_UPDATES = timedelta(minutes=4)
SCAN_INTERVAL = timedelta(minutes=5)

type TadoConfigEntry = ConfigEntry[TadoDataUpdateCoordinator]


def rate_limit_retry_after(reset_time: datetime, min_interval: float) -> float:
    """Return the delay before retrying an exhausted rate limit."""
    reset_time = reset_time.astimezone(ZoneInfo("Europe/Berlin"))
    today_reset = datetime.combine(
        reset_time.date(),
        time(hour=12, minute=0),
        tzinfo=ZoneInfo("Europe/Berlin"),
    )
    if today_reset <= reset_time < today_reset + timedelta(hours=1):
        return min_interval

    next_reset = today_reset
    if reset_time >= today_reset:
        next_reset = today_reset + timedelta(days=1)

    return max(
        min_interval,
        (next_reset.astimezone(UTC) - reset_time.astimezone(UTC)).total_seconds(),
    )


class TadoDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage API calls from and to Tado via PyTado."""

    tado: Tado
    home_id: int
    home_name: str
    config_entry: TadoConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TadoConfigEntry,
        tado: Tado,
        debug: bool = False,
    ) -> None:
        """Initialize the Tado data update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self._tado = tado
        self._fallback = config_entry.options.get(
            CONF_FALLBACK, CONST_OVERLAY_TADO_DEFAULT
        )
        self._debug = debug

        self.home_id: int
        self.home_name: str
        self.zones: list[dict[Any, Any]] = []
        self.devices: list[dict[Any, Any]] = []
        self.heating_circuits: dict[str, dict[str, Any]] = {}
        self._heating_circuits_loaded = False
        self.data: dict[str, Any] = {
            "device": {},
            "weather": {},
            "geofence": {},
            "zone": {},
            "zone_control": {},
        }

        self._current_interval: float = 0
        self._next_update: datetime | None = None
        self._time_until_reset: float = 0

    @property
    def fallback(self) -> str:
        """Return fallback flag to Smart Schedule."""
        return self._fallback

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the (initial) latest data from Tado."""

        def _load_tado_data() -> tuple[dict, list, list]:
            """Load Tado data in one call."""
            _LOGGER.debug("Preloading Tado data")
            return (
                self._tado.get_me(),
                self._tado.get_zones(),
                self._tado.get_devices(),
            )

        try:
            (
                tado_home_call,
                self.zones,
                self.devices,
            ) = await self.hass.async_add_executor_job(_load_tado_data)
        except RequestException as err:
            _LOGGER.debug("Checking rate limit")
            ratelimit = self.get_rate_limit()
            if ratelimit.get("remaining") == "0":
                self.data["rate_limit"] = ratelimit
                self._calculate_update_interval()
                raise UpdateFailed(
                    f"Tado API rate limit reached: {err}",
                    retry_after=self._current_interval,
                ) from err
            raise UpdateFailed(f"Error during Tado setup: {err}") from err

        if "homes" not in tado_home_call or not tado_home_call["homes"]:
            # PyTado turns an empty response body into an empty dict. Tado sends
            # one once the daily API call limit is reached, so refresh the rate
            # limit and the update interval before giving up on this cycle.
            self.data["rate_limit"] = self.get_rate_limit()
            self._calculate_update_interval()
            raise UpdateFailed(
                "Tado returned no home information, the daily API call limit has "
                "most likely been reached",
                retry_after=self._current_interval,
            )

        tado_home = tado_home_call["homes"][0]
        # /me usually has no generation, but Tado X homes return rooms
        # (roomId) instead of zones.
        if tado_home.get("generation", "").lower() == "line_x" or any(
            "roomId" in zone for zone in self.zones
        ):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="tado_x_unsupported",
                translation_placeholders={"home": tado_home["name"]},
            )
        self.home_id = tado_home["id"]
        self.home_name = tado_home["name"]

        # Heating circuits are configuration, so fetching them once is enough.
        if not self._heating_circuits_loaded:
            await self._async_fetch_heating_circuits()
            self._heating_circuits_loaded = True

        devices = await self._async_update_devices()
        zones = await self._async_update_zones()
        home = await self._async_update_home()

        self.data["device"] = devices
        self.data["zone"] = zones
        self.data["weather"] = home["weather"]
        self.data["geofence"] = home["geofence"]
        self.data["rate_limit"] = self.get_rate_limit()

        # Calculate the most recent update interval
        self._calculate_update_interval()

        return self.data

    @property
    def _is_any_zone_active(self) -> bool:
        """Check if any zone is currently active (heating or AC running)."""
        return any(
            (
                zone_data.heating_power_percentage is not None
                and zone_data.heating_power_percentage > 0
            )
            or zone_data.ac_power == "ON"
            for zone_data in self.data.get("zone", {}).values()
        )

    def _calculate_update_interval(self) -> None:
        """Calculate an update interval based on remaining calls and estimates."""

        # Tado resets somewhere between 12:00 and 13:00, Berlin time
        # So let's pretend we're in Berlin...
        reset_time = dt_util.now(ZoneInfo("Europe/Berlin"))

        today_reset = datetime.combine(
            reset_time.date(),
            time(hour=12, minute=0),
            tzinfo=ZoneInfo("Europe/Berlin"),
        )

        next_reset = today_reset
        if reset_time >= today_reset:
            next_reset = today_reset + timedelta(days=1)

        self._time_until_reset = (
            next_reset.astimezone(UTC) - reset_time.astimezone(UTC)
        ).total_seconds()

        # When any zone is actively heating, we use a shorter minimum
        # To prevent overshooting in temperature,
        # check if there's heating/cooling activity
        # Accept five minutes to "overshoot", else reset back to 30 minutes
        min_interval = 300 if self._is_any_zone_active else 1800

        remaining = self.data.get("rate_limit", {}).get("remaining")
        if remaining is None:
            # If rate limit info is unavailable, fall back to the static interval.
            self._current_interval = SCAN_INTERVAL.total_seconds()
            self.update_interval = SCAN_INTERVAL
            self._next_update = reset_time + timedelta(seconds=self._current_interval)
            _LOGGER.debug(
                "Rate limit info unavailable;"
                " using default update interval: %s seconds",
                self._current_interval,
            )
            return

        remaining_calls = int(remaining)
        if remaining_calls <= 0:
            # There is nothing left to spend until the limit resets. Falling back
            # to the default interval keeps polling every five minutes, which
            # spends the next budget as soon as it is handed out, so wait for the
            # reset instead.
            self._current_interval = rate_limit_retry_after(reset_time, min_interval)
            self.update_interval = timedelta(seconds=self._current_interval)
            self._next_update = reset_time + timedelta(seconds=self._current_interval)
            _LOGGER.debug(
                "Rate limit reached; waiting %s seconds for it to reset",
                self._current_interval,
            )
            return

        # Each refresh cycle costs 9 + len(zones) calls
        # Also take 10% of the remaining calls as buffer
        self._current_interval = max(
            min_interval,
            (self._time_until_reset * (9 + len(self.zones))) / (remaining_calls * 0.9),
        )

        self._next_update = reset_time + timedelta(seconds=self._current_interval)
        self.update_interval = timedelta(seconds=self._current_interval)

        _LOGGER.debug(
            "Calculated new update interval: %s seconds, for remaining calls: %s",
            self._current_interval,
            remaining_calls,
        )

    async def _async_update_devices(self) -> dict[str, dict]:
        """Update the device data from Tado."""

        try:
            devices = await self.hass.async_add_executor_job(self._tado.get_devices)
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado devices: {err}") from err

        if not devices:
            raise UpdateFailed(f"No linked devices found for home ID {self.home_id}")

        return await self.hass.async_add_executor_job(self._update_device_info, devices)

    def _update_device_info(self, devices: list[dict[str, Any]]) -> dict[str, dict]:
        """Update the device data from Tado."""
        mapped_devices: dict[str, dict] = {}
        for device in devices:
            device_short_serial_no = device["shortSerialNo"]
            _LOGGER.debug("Updating device %s", device_short_serial_no)
            try:
                if (
                    INSIDE_TEMPERATURE_MEASUREMENT
                    in device["characteristics"]["capabilities"]
                ):
                    _LOGGER.debug(
                        "Updating temperature offset for device %s",
                        device_short_serial_no,
                    )
                    device[TEMP_OFFSET] = self._tado.get_device_info(
                        device_short_serial_no, TEMP_OFFSET
                    )
            except RequestException as err:
                _LOGGER.error(
                    "Error updating device %s: %s", device_short_serial_no, err
                )

            _LOGGER.debug(
                "Device %s updated, with data: %s", device_short_serial_no, device
            )
            mapped_devices[device_short_serial_no] = device

        return mapped_devices

    async def _async_update_zones(self) -> dict[int, TadoZone]:
        """Update the zone data from Tado."""

        try:
            zone_states_call = await self.hass.async_add_executor_job(
                self._tado.get_zone_states
            )
            zone_states = zone_states_call["zoneStates"]
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado zones: {err}") from err

        mapped_zones: dict[int, TadoZone] = {}
        for zone_id_str, raw_state in zone_states.items():
            zone_id = int(zone_id_str)
            mapped_zones[zone_id] = await self._build_zone(zone_id, raw_state)

        return mapped_zones

    async def _build_zone(self, zone_id: int, raw_state: dict[str, Any]) -> TadoZone:
        """Fetch defaultOverlay for a zone and construct a TadoZone."""
        _LOGGER.debug("Updating zone %s", zone_id)
        try:
            overlay_default = await self.hass.async_add_executor_job(
                self._tado.get_zone_overlay_default, zone_id
            )
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado zone {zone_id}: {err}") from err

        data = TadoZone.from_data(zone_id, {**raw_state, **overlay_default})
        _LOGGER.debug("Zone %s updated, with data: %s", zone_id, data)
        return data

    async def _update_zone(self, zone_id: int) -> TadoZone:
        """Fetch the latest state for a single zone (used after overlay changes)."""
        _LOGGER.debug("Refreshing zone %s after overlay change", zone_id)
        try:
            data = await self.hass.async_add_executor_job(
                self._tado.get_zone_state, zone_id
            )
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado zone {zone_id}: {err}") from err

        _LOGGER.debug("Zone %s updated, with data: %s", zone_id, data)
        return data

    async def _async_update_home(self) -> dict[str, dict]:
        """Update the home data from Tado."""

        def _get_home_data() -> tuple[dict, dict]:
            """Get the weather and geofence data for the home."""
            return self._tado.get_weather(), self._tado.get_home_state()

        try:
            weather, geofence = await self.hass.async_add_executor_job(_get_home_data)
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado home: {err}") from err

        _LOGGER.debug(
            "Home data updated, with weather and geofence data: %s, %s",
            weather,
            geofence,
        )

        return {"weather": weather, "geofence": geofence}

    async def get_capabilities(self, zone_id: int | str) -> dict:
        """Fetch the capabilities from Tado."""

        try:
            return await self.hass.async_add_executor_job(
                self._tado.get_capabilities, zone_id
            )
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado data: {err}") from err

    async def get_auto_geofencing_supported(self) -> bool:
        """Fetch the auto geofencing supported from Tado."""

        try:
            return await self.hass.async_add_executor_job(
                self._tado.get_auto_geofencing_supported
            )
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado data: {err}") from err

    async def reset_zone_overlay(self, zone_id):
        """Reset the zone back to the default operation."""

        try:
            await self.hass.async_add_executor_job(
                self._tado.reset_zone_overlay, zone_id
            )
            await self._update_zone(zone_id)
        except RequestException as err:
            raise UpdateFailed(f"Error resetting Tado data: {err}") from err

    async def set_presence(
        self,
        presence=PRESET_HOME,
    ):
        """Set the presence to home, away or auto."""

        if presence == PRESET_AWAY:
            await self.hass.async_add_executor_job(self._tado.set_away)
        elif presence == PRESET_HOME:
            await self.hass.async_add_executor_job(self._tado.set_home)
        elif presence == PRESET_AUTO:
            await self.hass.async_add_executor_job(self._tado.set_auto)

    async def set_zone_overlay(
        self,
        zone_id=None,
        overlay_mode=None,
        temperature=None,
        duration=None,
        device_type="HEATING",
        mode=None,
        fan_speed=None,
        swing=None,
        fan_level=None,
        vertical_swing=None,
        horizontal_swing=None,
    ) -> None:
        """Set a zone overlay."""

        _LOGGER.debug(
            "Set overlay for zone %s: overlay_mode=%s,"
            " temp=%s, duration=%s, type=%s, mode=%s,"
            " fan_speed=%s, swing=%s, fan_level=%s,"
            " vertical_swing=%s, horizontal_swing=%s",
            zone_id,
            overlay_mode,
            temperature,
            duration,
            device_type,
            mode,
            fan_speed,
            swing,
            fan_level,
            vertical_swing,
            horizontal_swing,
        )

        try:
            await self.hass.async_add_executor_job(
                self._tado.set_zone_overlay,
                zone_id,
                overlay_mode,
                temperature,
                duration,
                device_type,
                "ON",
                mode,
                fan_speed,
                swing,
                fan_level,
                vertical_swing,
                horizontal_swing,
            )

        except RequestException as err:
            raise UpdateFailed(f"Error setting Tado overlay: {err}") from err

        await self._update_zone(zone_id)

    async def set_zone_off(self, zone_id, overlay_mode, device_type="HEATING"):
        """Set a zone to off."""
        try:
            await self.hass.async_add_executor_job(
                self._tado.set_zone_overlay,
                zone_id,
                overlay_mode,
                None,
                None,
                device_type,
                "OFF",
            )
        except RequestException as err:
            raise UpdateFailed(f"Error setting Tado overlay: {err}") from err

        await self._update_zone(zone_id)

    async def set_temperature_offset(self, device_id, offset):
        """Set temperature offset of device."""
        try:
            await self.hass.async_add_executor_job(
                self._tado.set_temp_offset, device_id, offset
            )
        except RequestException as err:
            raise UpdateFailed(f"Error setting Tado temperature offset: {err}") from err

    async def set_meter_reading(self, reading: int) -> dict[str, Any]:
        """Send meter reading to Tado."""
        dt: str = dt_util.now().strftime("%Y-%m-%d")
        if self._tado is None:
            raise HomeAssistantError("Tado client is not initialized")

        try:
            return await self.hass.async_add_executor_job(
                self._tado.set_eiq_meter_readings, dt, reading
            )
        except RequestException as err:
            raise UpdateFailed(f"Error setting Tado meter reading: {err}") from err

    async def set_child_lock(self, device_id: str, enabled: bool) -> None:
        """Set child lock of device."""
        try:
            await self.hass.async_add_executor_job(
                self._tado.set_child_lock,
                device_id,
                enabled,
            )
        except RequestException as exc:
            raise HomeAssistantError(f"Error setting Tado child lock: {exc}") from exc

    async def _async_fetch_heating_circuits(self) -> None:
        """Fetch the heating circuits and their current per-zone assignment."""
        heating_zones = [zone for zone in self.zones if zone["type"] == TYPE_HEATING]
        if not heating_zones:
            return

        def _load_circuits() -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
            return self._tado.get_heating_circuits(), {
                zone["id"]: self._tado.get_zone_control(zone["id"])
                for zone in heating_zones
            }

        try:
            circuits, controls = await self.hass.async_add_executor_job(_load_circuits)
        except RequestException as err:
            raise UpdateFailed(f"Error updating Tado heating circuits: {err}") from err

        self.heating_circuits = {
            circuit["driverShortSerialNo"]: circuit for circuit in circuits
        }
        self.data["zone_control"] = controls

    async def set_heating_circuit(
        self, zone_id: int, circuit_number: int | None
    ) -> None:
        """Assign a heating circuit to a zone, or clear it when None."""
        try:
            await self.hass.async_add_executor_job(
                self._tado.set_zone_heating_circuit, zone_id, circuit_number
            )
        except RequestException as err:
            raise HomeAssistantError(
                f"Error setting Tado heating circuit for zone {zone_id}: {err}"
            ) from err

        self.data["zone_control"][zone_id]["heatingCircuit"] = circuit_number

    def get_rate_limit(self) -> dict[str, str]:
        """Get the current rate limit status from Tado."""
        return self._tado.rate_limit_info()
