"""Coordinator for the Tado integration."""

from datetime import datetime, time, timedelta
import logging
import math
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
# Settings (temperature offsets and default overlays) rarely change, so they
# are only fetched again after this interval. A reload of the config entry
# always fetches them.
SETTINGS_REFRESH_INTERVAL = timedelta(hours=6)
# Devices, zone states, weather and home state are fetched on every refresh.
CALLS_PER_REFRESH = 4

type TadoConfigEntry = ConfigEntry[TadoDataUpdateCoordinator]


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
        self._temperature_offsets: dict[str, dict[str, Any]] = {}
        self._offset_changes = 0
        self._uncached_offsets = 0
        self._overlay_defaults: dict[int, dict[str, Any]] = {}
        self._settings_updated: datetime | None = None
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
    async def _async_setup(self) -> None:
        """Fetch the home, its zones and heating circuits once."""

        def _load_home() -> tuple[dict, list]:
            """Load the home and its zones in one executor job."""
            return self._tado.get_me(), self._tado.get_zones()

        try:
            tado_me, self.zones = await self.hass.async_add_executor_job(_load_home)
        except RequestException as err:
            raise self._update_failed(err) from err

        tado_home = tado_me["homes"][0]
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

        await self._async_fetch_heating_circuits()

    def _update_failed(self, err: RequestException) -> UpdateFailed:
        """Return the error to raise when the Tado data can't be fetched."""
        _LOGGER.debug("Checking rate limit")
        if self.get_rate_limit().get("remaining") == "0":
            return UpdateFailed(f"Tado API rate limit reached: {err}")
        return UpdateFailed(f"Error during Tado setup: {err}")

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the latest data from Tado."""
        refresh_settings = (
            self._settings_updated is None
            or dt_util.utcnow() - self._settings_updated >= SETTINGS_REFRESH_INTERVAL
        )
        if refresh_settings:
            self._temperature_offsets.clear()
            self._overlay_defaults.clear()

        try:
            self.devices = await self.hass.async_add_executor_job(
                self._tado.get_devices
            )
        except RequestException as err:
            raise self._update_failed(err) from err

        devices = await self._async_update_devices()
        zones = await self._async_update_zones()
        # The settings are in place now: a failing home fetch below must not
        # make the next refresh fetch them all again.
        if refresh_settings:
            self._settings_updated = dt_util.utcnow()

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

        self._time_until_reset = (next_reset - reset_time).total_seconds()

        # When any zone is actively heating, we use a shorter minimum
        # To prevent overshooting in temperature,
        # check if there's heating/cooling activity
        # Accept five minutes to "overshoot", else reset back to 30 minutes
        min_interval = 300 if self._is_any_zone_active else 1800

        remaining_calls = int(self.data.get("rate_limit", {}).get("remaining", 0))
        if remaining_calls is None or remaining_calls <= 0:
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

        # Each refresh costs CALLS_PER_REFRESH calls, plus one for every
        # temperature offset that couldn't be fetched, which is retried. A
        # settings refresh adds one call for every temperature offset and
        # every default overlay: reserve them for every settings refresh due
        # before the reset (one due at the reset counts towards the next
        # quota). Also take 10% of the remaining calls as buffer.
        settings_refreshes = 0
        if self._settings_updated is not None:
            settings_due = self._settings_updated + SETTINGS_REFRESH_INTERVAL
            if settings_due < next_reset:
                settings_refreshes = math.ceil(
                    (next_reset - settings_due) / SETTINGS_REFRESH_INTERVAL
                )
        calls_per_refresh = CALLS_PER_REFRESH + self._uncached_offsets
        calls_per_settings_refresh = len(self._temperature_offsets) + len(
            self._overlay_defaults
        )
        usable_calls = remaining_calls * 0.9
        if usable_calls > settings_refreshes * (
            calls_per_refresh + calls_per_settings_refresh
        ):
            # More polls than settings refreshes: only some polls fetch them.
            polls = (
                usable_calls - settings_refreshes * calls_per_settings_refresh
            ) / calls_per_refresh
        else:
            # Fewer polls than settings refreshes: every poll fetches them.
            polls = usable_calls / (calls_per_refresh + calls_per_settings_refresh)
        # Never wait past the reset, when the quota is full again.
        interval = min(self._time_until_reset / polls, self._time_until_reset)
        self._current_interval = max(min_interval, interval)

        self._next_update = reset_time + timedelta(seconds=self._current_interval)
        self.update_interval = timedelta(seconds=self._current_interval)

        _LOGGER.debug(
            "Calculated new update interval: %s seconds, for remaining calls: %s",
            self._current_interval,
            remaining_calls,
        )

    async def _async_update_devices(self) -> dict[str, dict]:
        """Update the device data from Tado."""

        if not self.devices:
            raise UpdateFailed(f"No linked devices found for home ID {self.home_id}")

        offset_changes = self._offset_changes
        (
            mapped_devices,
            fetched_offsets,
            self._uncached_offsets,
        ) = await self.hass.async_add_executor_job(
            self._update_device_info, self.devices, dict(self._temperature_offsets)
        )
        # Don't keep offsets fetched while HA was changing an offset.
        if offset_changes == self._offset_changes:
            self._temperature_offsets.update(fetched_offsets)
        return mapped_devices

    def _update_device_info(
        self, devices: list[dict[str, Any]], cached_offsets: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, dict], dict[str, dict[str, Any]], int]:
        """Update the device data from Tado.

        Return the devices, the offsets fetched, and how many couldn't be.
        """
        mapped_devices: dict[str, dict] = {}
        fetched_offsets: dict[str, dict[str, Any]] = {}
        failed_offsets = 0
        for device in devices:
            device_short_serial_no = device["shortSerialNo"]
            _LOGGER.debug("Updating device %s", device_short_serial_no)
            if (
                INSIDE_TEMPERATURE_MEASUREMENT
                in device["characteristics"]["capabilities"]
            ):
                if device_short_serial_no in cached_offsets:
                    device[TEMP_OFFSET] = cached_offsets[device_short_serial_no]
                else:
                    _LOGGER.debug(
                        "Updating temperature offset for device %s",
                        device_short_serial_no,
                    )
                    try:
                        device[TEMP_OFFSET] = fetched_offsets[
                            device_short_serial_no
                        ] = self._tado.get_device_info(
                            device_short_serial_no, TEMP_OFFSET
                        )
                    except RequestException as err:
                        failed_offsets += 1
                        _LOGGER.error(
                            "Error updating device %s: %s", device_short_serial_no, err
                        )

            _LOGGER.debug(
                "Device %s updated, with data: %s", device_short_serial_no, device
            )
            mapped_devices[device_short_serial_no] = device

        return mapped_devices, fetched_offsets, failed_offsets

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
        """Construct a TadoZone with the zone's (cached) defaultOverlay."""
        _LOGGER.debug("Updating zone %s", zone_id)
        overlay_default = self._overlay_defaults.get(zone_id)
        if overlay_default is None:
            try:
                fetched = await self.hass.async_add_executor_job(
                    self._tado.get_zone_overlay_default, zone_id
                )
            except RequestException as err:
                raise UpdateFailed(
                    f"Error updating Tado zone {zone_id}: {err}"
                ) from err
            overlay_default = self._overlay_defaults[zone_id] = fetched or {}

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

        # Fetch the new offset of this device on the next refresh.
        self._offset_changes += 1
        self._temperature_offsets.pop(device_id, None)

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
