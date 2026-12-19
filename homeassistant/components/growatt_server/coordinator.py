"""Coordinator module for managing Growatt data fetching."""

import datetime as dt
import json
import logging
import math
from typing import TYPE_CHECKING, Any, override

import growattServer
from growattServer import GrowattV1ApiErrorCode
from requests import RequestException

from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    BATT_MODE_BATTERY_FIRST,
    BATT_MODE_GRID_FIRST,
    BATT_MODE_LOAD_FIRST,
    DEFAULT_URL,
    DOMAIN,
    LOGIN_INVALID_AUTH_CODE,
    RATE_LIMIT_RETRY_AFTER,
    V1_DEVICE_TYPES,
)
from .models import GrowattRuntimeData

if TYPE_CHECKING:
    from .sensor.sensor_entity_description import GrowattSensorEntityDescription

type GrowattConfigEntry = ConfigEntry[GrowattRuntimeData]

SCAN_INTERVAL = dt.timedelta(minutes=5)
_MAX_POWER_READING_AGE = dt.timedelta(minutes=10)

_LOGGER = logging.getLogger(__name__)

# Growatt reports an unset setting as the string "null" or as an empty string,
# not by omitting the key.
NULL_SENTINELS = (None, "null", "")


def _latest_power_value(
    power_overview: dict[str, Any], now: dt.datetime
) -> float | None:
    """Return the newest recent power value from a plant power overview."""
    latest_time: dt.datetime | None = None
    latest_power: float | None = None

    for reading in power_overview.get("powers", []):
        power = reading.get("power")
        timestamp = reading.get("time")
        if power is None or not isinstance(timestamp, str):
            continue
        try:
            reading_time = dt_util.parse_datetime(timestamp)
        except ValueError:
            continue
        if reading_time is None:
            continue
        if reading_time.tzinfo is None:
            reading_time = reading_time.replace(tzinfo=dt_util.get_default_time_zone())
        if reading_time > now or now - reading_time > _MAX_POWER_READING_AGE:
            continue
        try:
            power_value = float(power)
        except TypeError, ValueError:
            continue
        if not math.isfinite(power_value):
            continue
        if latest_time is None or reading_time > latest_time:
            latest_time = reading_time
            latest_power = power_value

    return latest_power


class GrowattCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage Growatt data fetching."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GrowattConfigEntry,
        device_id: str,
        device_type: str,
        plant_id: str,
    ) -> None:
        """Initialize the coordinator."""
        self.api_version = (
            "v1" if config_entry.data.get("auth_type") == "api_token" else "classic"
        )
        self.device_id = device_id
        self.device_type = device_type
        self.plant_id = plant_id
        self.previous_values: dict[str, Any] = {}
        self._pre_reset_values: dict[str, float] = {}
        # Populated during _sync_update_data when request_device_list_scan() was called.
        # Consumed by _async_scan_for_new_devices to avoid a separate executor job
        # and the extra login() call that would otherwise be required (Classic API).
        # Thread safety: written in the executor thread, read on the event loop after
        # async_refresh() awaits the executor job — ordering guarantees safe access.
        self.device_list: list[dict[str, str]] | None = None
        self.rate_limited_until: dt.datetime | None = None
        # Flag set on the event loop (request_device_list_scan) and consumed in the
        # executor thread (_sync_update_data). Bool assignment is atomic under CPython's GIL.
        self._fetch_device_list: bool = False

        # api is an OpenApiV1 (v1) or its base class GrowattApi (classic), chosen
        # by api_version. The two expose different method sets, and mypy cannot
        # narrow self.api by api_version at each call site, so it is typed as Any.
        self.api: Any
        if self.api_version == "v1":
            self.username = None
            self.password = None
            self.url = config_entry.data.get(CONF_URL, DEFAULT_URL)
            self.token = config_entry.data["token"]
            self.api = growattServer.OpenApiV1(token=self.token)
            self.api.server_url = self.url
        elif self.api_version == "classic":
            self.username = config_entry.data.get(CONF_USERNAME)
            self.password = config_entry.data[CONF_PASSWORD]
            self.url = config_entry.data.get(CONF_URL, DEFAULT_URL)
            self.api = growattServer.GrowattApi(
                add_random_user_id=True, agent_identifier=self.username
            )
            self.api.server_url = self.url
        else:
            raise ValueError(f"Unknown API version: {self.api_version}")

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} ({device_id})",
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
        )

    def _sync_fetch_device_list(self) -> None:
        """Fetch the device list for the current plant."""
        if self.api_version == "v1":
            try:
                devices_dict = self.api.device_list(self.plant_id)
                devices = devices_dict.get("devices", [])
                self.device_list = [
                    {
                        "deviceSn": device.get("device_sn", ""),
                        "deviceType": V1_DEVICE_TYPES[device.get("type")],
                    }
                    for device in devices
                    if device.get("type") in V1_DEVICE_TYPES
                ]
            except growattServer.GrowattV1ApiError as err:
                if err.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="auth_failed",
                        translation_placeholders={"error": err.error_msg or str(err)},
                    ) from err
                _LOGGER.debug("Failed to fetch V1 device list during scan: %s", err)
                self.device_list = None
        else:
            try:
                # login() was already called above; reuse the same session.
                devices = self.api.device_list(self.plant_id)
                self.device_list = [
                    {
                        "deviceSn": device["deviceSn"],
                        "deviceType": device["deviceType"],
                    }
                    for device in devices
                ]
            except (
                RequestException,
                json.JSONDecodeError,
                KeyError,
                TypeError,
            ) as err:
                _LOGGER.debug(
                    "Failed to fetch Classic device list during scan: %s", err
                )
                self.device_list = None

    def _sync_update_data(self) -> dict[str, Any]:
        """Update data via library synchronously."""
        _LOGGER.debug("Updating data for %s (%s)", self.device_id, self.device_type)

        # Consume the scan flag immediately so it is cleared even if an exception
        # is raised later in this method.
        fetch_device_list = self._fetch_device_list
        self._fetch_device_list = False

        # login only required for classic API
        if self.api_version == "classic":
            login_response = self.api.login(self.username, self.password)
            if not login_response.get("success"):
                msg = login_response.get("msg", "Unknown error")
                if msg == LOGIN_INVALID_AUTH_CODE:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="invalid_credentials",
                    )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="login_failed",
                    translation_placeholders={"message": msg},
                )

        if self.device_type == "total":
            if self.api_version == "v1":
                # The V1 Plant APIs do not provide the same
                # information as the classic plant_info() API
                # More specifically:
                # 1. There is no monetary information to be
                #    found, so today and lifetime money is not
                #    available
                # 2. There is no nominal power, this is
                #    provided by inverter min_energy()
                # This means, for the total coordinator we can
                # only fetch and map the following:
                # todayEnergy -> today_energy
                # totalEnergy -> total_energy
                # invTodayPpv -> current_power
                try:
                    total_info = self.api.plant_energy_overview(self.plant_id)
                except growattServer.GrowattV1ApiError as err:
                    if err.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                        raise ConfigEntryAuthFailed(
                            translation_domain=DOMAIN,
                            translation_key="auth_failed",
                            translation_placeholders={
                                "error": err.error_msg or str(err)
                            },
                        ) from err
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="fetch_data_failed",
                        translation_placeholders={"error": str(err)},
                    ) from err
                total_info["todayEnergy"] = total_info["today_energy"]
                total_info["totalEnergy"] = total_info["total_energy"]
                # The plant power overview is authoritative for instantaneous power.
                # Plant energy overview's current_power is only a fallback on error;
                # it can report zero while production continues.
                current_power = total_info["current_power"] * 1000
                now = dt_util.now()
                try:
                    power_overview = self.api.plant_power_overview(
                        self.plant_id, now.date()
                    )
                except (growattServer.GrowattV1ApiError, RequestException) as err:
                    _LOGGER.debug(
                        "Failed to fetch plant power overview for %s: %s",
                        self.plant_id,
                        err,
                    )
                else:
                    if (
                        latest_power := _latest_power_value(power_overview, now)
                    ) is not None:
                        current_power = latest_power
                total_info["invTodayPpv"] = current_power
            else:
                # Classic API: use plant_info as before.
                # Copy the response to avoid mutating the dict returned by the library
                # (important for test mocks, harmless in production).
                total_info = dict(self.api.plant_info(self.device_id))
                del total_info["deviceList"]
                plant_money_text, currency = total_info["plantMoneyText"].split("/")
                total_info["plantMoneyText"] = plant_money_text
                total_info["currency"] = currency
            if fetch_device_list:
                self._sync_fetch_device_list()
            _LOGGER.debug("Total info for plant %s: %r", self.plant_id, total_info)
            self.data = total_info
        elif self.device_type == "inverter":
            self.data = self.api.inverter_detail(self.device_id)
        elif self.device_type == "min":
            # Open API V1: min device
            try:
                min_details = self.api.min_detail(self.device_id)
                min_settings = self.api.min_settings(self.device_id)
                min_energy = self.api.min_energy(self.device_id)
            except growattServer.GrowattV1ApiError as err:
                if err.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="auth_failed",
                        translation_placeholders={"error": err.error_msg or str(err)},
                    ) from err
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="fetch_data_failed",
                    translation_placeholders={"error": str(err)},
                ) from err

            min_info = {**min_details, **min_settings, **min_energy}
            self.data = min_info
            _LOGGER.debug("min_info for device %s: %r", self.device_id, min_info)
        elif self.device_type == "tlx":
            tlx_info = self.api.tlx_detail(self.device_id)
            self.data = tlx_info["data"]
            _LOGGER.debug("tlx_info for device %s: %r", self.device_id, tlx_info)
        elif self.device_type == "storage":
            storage_info_detail = self.api.storage_params(self.device_id)
            storage_energy_overview = self.api.storage_energy_overview(
                self.plant_id, self.device_id
            )
            self.data = {
                **storage_info_detail["storageDetailBean"],
                **storage_energy_overview,
            }
        elif self.device_type == "sph":
            try:
                sph_detail = self.api.sph_detail(self.device_id)
                sph_energy = self.api.sph_energy(self.device_id)
            except growattServer.GrowattV1ApiError as err:
                if err.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="auth_failed",
                        translation_placeholders={"error": err.error_msg or str(err)},
                    ) from err
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="fetch_data_failed",
                    translation_placeholders={"error": str(err)},
                ) from err

            combined = {**sph_detail, **sph_energy}

            # Parse last update timestamp from sph_energy "time" field
            time_str = sph_energy.get("time")
            if time_str:
                try:
                    parsed = dt.datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
                    combined["lastdataupdate"] = parsed.replace(
                        tzinfo=dt_util.get_default_time_zone()
                    )
                except ValueError, TypeError:
                    _LOGGER.debug(
                        "Could not parse SPH time field for %s: %r",
                        self.device_id,
                        time_str,
                    )

            self.data = combined
            _LOGGER.debug("sph_info for device %s: %r", self.device_id, self.data)
        elif self.device_type == "mix":
            mix_info = self.api.mix_info(self.device_id)
            mix_totals = self.api.mix_totals(self.device_id, self.plant_id)
            mix_system_status = self.api.mix_system_status(
                self.device_id, self.plant_id
            )
            mix_detail = self.api.mix_detail(self.device_id, self.plant_id)

            # Get the chart data and work out the time of the last entry
            mix_chart_entries = mix_detail["chartData"]
            sorted_keys = sorted(mix_chart_entries)

            if sorted_keys:
                # Create datetime from the latest entry
                date_now = dt_util.now().date()
                last_updated_time = dt_util.parse_time(str(sorted_keys[-1]))
                mix_detail["lastdataupdate"] = dt.datetime.combine(
                    date_now,
                    last_updated_time,  # type: ignore[arg-type]
                    dt_util.get_default_time_zone(),
                )

            # Dashboard data for mix system
            dashboard_data = self.api.dashboard_data(self.plant_id)
            dashboard_values_for_mix = {
                "etouser_combined": float(dashboard_data["etouser"].replace("kWh", ""))
            }
            self.data = {
                **mix_info,
                **mix_totals,
                **mix_system_status,
                **mix_detail,
                **dashboard_values_for_mix,
            }
        _LOGGER.debug(
            "Finished updating data for %s (%s)",
            self.device_id,
            self.device_type,
        )

        return self.data

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Asynchronously update data via library."""
        try:
            return await self.hass.async_add_executor_job(self._sync_update_data)
        except json.decoder.JSONDecodeError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="fetch_data_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except growattServer.GrowattRateLimitError as err:
            self.rate_limited_until = dt_util.utcnow() + RATE_LIMIT_RETRY_AFTER
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rate_limit_exceeded",
                retry_after=RATE_LIMIT_RETRY_AFTER.total_seconds(),
            ) from err

    def request_device_list_scan(self) -> None:
        """Request that the next _sync_update_data also fetches the device list.

        Setting this flag before async_refresh() keeps the device_list call in
        the same executor thread as the existing login() + plant-overview fetch,
        so no extra login is needed and there is no thread-safety concern.
        """
        self._fetch_device_list = True

    def get_currency(self):
        """Get the currency."""
        return self.data.get("currency")

    def get_data(
        self, entity_description: GrowattSensorEntityDescription
    ) -> str | int | float | dt.datetime | dt.date | None:
        """Get the data."""
        variable = entity_description.api_key
        api_value = self.data.get(variable)
        previous_value = self.previous_values.get(variable)
        return_value = api_value

        # If we have a 'drop threshold' specified, then check it and correct if needed
        if (
            entity_description.previous_value_drop_threshold is not None
            and previous_value is not None
            and api_value is not None
        ):
            _LOGGER.debug(
                (
                    "%s - Drop threshold specified (%s), checking for drop... API"
                    " Value: %s, Previous Value: %s"
                ),
                entity_description.name,
                entity_description.previous_value_drop_threshold,
                api_value,
                previous_value,
            )
            diff = float(api_value) - float(previous_value)

            # Check if the value has dropped (negative value i.e. < 0) and it has only
            # dropped by a small amount, if so, use the previous value.
            # Note - The energy dashboard takes care of drops within 10%
            # of the current value, however if the value is low e.g. 0.2
            # and drops by 0.1 it classes as a reset.
            if -(entity_description.previous_value_drop_threshold) <= diff < 0:
                _LOGGER.debug(
                    (
                        "Diff is negative, but only by a small amount therefore not a"
                        " nightly reset, using previous value (%s) instead of api value"
                        " (%s)"
                    ),
                    previous_value,
                    api_value,
                )
                return_value = previous_value
            else:
                _LOGGER.debug(
                    "%s - No drop detected, using API value", entity_description.name
                )

        # Lifetime total values should always be increasing, they will never reset,
        # however the API sometimes returns 0 values when the clock turns to 00:00
        # local time in that scenario we should just return the previous value
        if entity_description.never_resets and api_value == 0 and previous_value:
            _LOGGER.debug(
                (
                    "API value is 0, but this value should never reset, returning"
                    " previous value (%s) instead"
                ),
                previous_value,
            )
            return_value = previous_value

        # Suppress midnight bounce for TOTAL_INCREASING "today" sensors.
        # The Growatt API sometimes delivers stale yesterday values after a midnight
        # reset (0 → stale → 0), causing TOTAL_INCREASING double-counting.
        if (
            entity_description.state_class is SensorStateClass.TOTAL_INCREASING
            and not entity_description.never_resets
            and return_value is not None
            and previous_value is not None
        ):
            current_val = float(return_value)
            prev_val = float(previous_value)
            if prev_val > 0 and current_val == 0:
                # Value dropped to 0 from a positive level — track it.
                self._pre_reset_values[variable] = prev_val
            elif variable in self._pre_reset_values:
                pre_reset = self._pre_reset_values[variable]
                if current_val == pre_reset:
                    # Value equals yesterday's final value — the API is
                    # serving a stale cached response (bounce)
                    _LOGGER.debug(
                        "Suppressing midnight bounce for %s: stale value %s matches "
                        "pre-reset value, keeping %s",
                        variable,
                        current_val,
                        previous_value,
                    )
                    return_value = previous_value
                elif current_val > 0:
                    # Genuine new-day production — clear tracking
                    del self._pre_reset_values[variable]

        # Note: previous_values stores the *output* value (after suppression),
        # not the raw API value. This is intentional — after a suppressed bounce,
        # previous_value will be 0, which is what downstream comparisons need.
        self.previous_values[variable] = return_value

        return return_value

    async def update_time_segment(
        self, segment_id: int, batt_mode: int, start_time, end_time, enabled: bool
    ) -> None:
        """Update an inverter time segment.

        Args:
            segment_id: Time segment ID (1-9)
            batt_mode: Battery mode (0=load first, 1=battery first, 2=grid first)
            start_time: Start time (datetime.time object)
            end_time: End time (datetime.time object)
            enabled: Whether the segment is enabled
        """
        _LOGGER.debug(
            "Updating time segment %d for device %s (mode=%d, %s-%s, enabled=%s)",
            segment_id,
            self.device_id,
            batt_mode,
            start_time,
            end_time,
            enabled,
        )

        if self.api_version != "v1":
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="token_auth_required",
            )

        try:
            # Use V1 API for token authentication
            # The library's _process_response will raise
            # GrowattV1ApiError if error_code != 0
            await self.hass.async_add_executor_job(
                self.api.min_write_time_segment,
                self.device_id,
                segment_id,
                batt_mode,
                start_time,
                end_time,
                enabled,
            )
        except growattServer.GrowattV1ApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="api_error_with_code",
                translation_placeholders={
                    "error": err.error_msg or str(err),
                    "code": str(err.error_code),
                },
            ) from err

        # Update coordinator's cached data without making an
        # API call (avoids rate limit)
        if self.data:
            # Update the time segment data in the cache
            self.data[f"forcedTimeStart{segment_id}"] = start_time.strftime("%H:%M")
            self.data[f"forcedTimeStop{segment_id}"] = end_time.strftime("%H:%M")
            self.data[f"time{segment_id}Mode"] = batt_mode
            self.data[f"forcedStopSwitch{segment_id}"] = 1 if enabled else 0

            # Notify entities of the updated data (no API call)
            self.async_set_updated_data(self.data)

    async def read_time_segments(self) -> list[dict]:
        """Read time segments from an inverter.

        Returns:
            List of dictionaries containing segment information
        """
        _LOGGER.debug("Reading time segments for device %s", self.device_id)

        if self.api_version != "v1":
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="token_auth_required",
            )

        # Ensure we have current data
        if not self.data:
            _LOGGER.debug("Coordinator data not available, triggering refresh")
            await self.async_refresh()

        time_segments = []

        # Extract time segments from coordinator data
        for i in range(1, 10):  # Segments 1-9
            segment = self._parse_time_segment(i)
            time_segments.append(segment)

        return time_segments

    def _parse_time_segment(self, segment_id: int) -> dict:
        """Parse a single time segment from coordinator data."""
        # Get raw time values - these should always be present from the API
        start_time_raw = self.data.get(f"forcedTimeStart{segment_id}")
        end_time_raw = self.data.get(f"forcedTimeStop{segment_id}")

        # Handle 'null' or empty values from API
        if start_time_raw in ("null", None, ""):
            start_time_raw = "00:00"
        if end_time_raw in ("null", None, ""):
            end_time_raw = "00:00"

        # Format times with leading zeros (HH:MM)
        start_time = self._format_time(str(start_time_raw))
        end_time = self._format_time(str(end_time_raw))

        # Get battery mode
        batt_mode_int = int(
            self.data.get(f"time{segment_id}Mode", BATT_MODE_LOAD_FIRST)
        )

        # Map numeric mode to string key (matches update_time_segment input format)
        mode_map = {
            BATT_MODE_LOAD_FIRST: "load_first",
            BATT_MODE_BATTERY_FIRST: "battery_first",
            BATT_MODE_GRID_FIRST: "grid_first",
        }
        batt_mode = mode_map.get(batt_mode_int, "load_first")

        # Get enabled status
        enabled = bool(int(self.data.get(f"forcedStopSwitch{segment_id}", 0)))

        return {
            "segment_id": segment_id,
            "start_time": start_time,
            "end_time": end_time,
            "batt_mode": batt_mode,
            "enabled": enabled,
        }

    async def _fetch_classic_mix_settings(self, required_keys: list[str]) -> dict:
        """Fetch classic Mix settings (getMixSetParams) for the AC read services."""
        try:
            response = await self.hass.async_add_executor_job(
                self.api.get_mix_inverter_settings, self.device_id
            )
        except (RequestException, json.JSONDecodeError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="mix_settings_read_failed",
            ) from err
        # Unlike its siblings, this endpoint returns the raw envelope unvalidated,
        # so any level of it can be a non-object on a failure payload.
        obj = response.get("obj") if isinstance(response, dict) else None
        settings = obj.get("mixBean") if isinstance(obj, dict) else None
        if not isinstance(settings, dict) or not settings:
            _LOGGER.debug(
                "No mixBean in settings response for %s: %r", self.device_id, response
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="mix_settings_empty",
            )
        # Every write is a read-merge-write, so a field missing here would be
        # written back as a 0/100/disabled default over whatever the device
        # currently holds. Reject the payload instead of silently losing it.
        if missing := [k for k in required_keys if settings.get(k) in NULL_SENTINELS]:
            _LOGGER.debug(
                "Incomplete mixBean for %s, missing %s: %r",
                self.device_id,
                missing,
                settings,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="mix_settings_incomplete",
            )
        return settings

    @staticmethod
    def _ac_period_keys(time_type: str) -> list[str]:
        """List the per-period settings keys for a charge/discharge schedule."""
        return [
            f"forced{time_type}{field}{i}"
            for i in range(1, 4)
            for field in ("TimeStart", "TimeStop", "StopSwitch")
        ]

    def _parse_ac_time_periods(self, settings: dict, time_type: str) -> list[dict]:
        """Parse AC charge/discharge time periods from classic Mix settings data."""
        return [
            {
                "period_id": i,
                "start_time": self._parse_ac_time(
                    settings[f"forced{time_type}TimeStart{i}"]
                ),
                "end_time": self._parse_ac_time(
                    settings[f"forced{time_type}TimeStop{i}"]
                ),
                "enabled": self._parse_ac_int(
                    settings[f"forced{time_type}StopSwitch{i}"]
                )
                == 1,
            }
            for i in range(1, 4)
        ]

    @staticmethod
    def _invalid_mix_settings() -> HomeAssistantError:
        """Build the error raised when a Mix settings value cannot be parsed."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="mix_settings_invalid",
        )

    def _parse_ac_time(self, time_raw: Any) -> str:
        """Parse a classic Mix schedule time, rejecting values that do not parse."""
        # _format_time maps anything unparsable to 00:00, which a read-merge-write
        # would then write over the device's real period.
        try:
            hour, minute = (int(part) for part in str(time_raw).split(":"))
        except ValueError as err:
            raise self._invalid_mix_settings() from err
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise self._invalid_mix_settings()
        return f"{hour:02d}:{minute:02d}"

    def _parse_ac_int(self, raw: Any) -> int:
        """Parse an integer classic Mix setting, rejecting values that do not parse."""
        try:
            return int(raw)
        except (TypeError, ValueError) as err:
            raise self._invalid_mix_settings() from err

    def _format_time(self, time_raw: str) -> str:
        """Format time string to HH:MM format."""
        try:
            parts = str(time_raw).split(":")
            hour = int(parts[0])
            minute = int(parts[1])
        except ValueError, IndexError:
            return "00:00"
        else:
            return f"{hour:02d}:{minute:02d}"

    @staticmethod
    def _encode_periods(periods: list[dict]) -> list[str]:
        """Flatten schedule periods into classic mixSet positional params."""
        return [
            value
            for period in periods
            for value in (
                str(period["start_time"].hour),
                str(period["start_time"].minute),
                str(period["end_time"].hour),
                str(period["end_time"].minute),
                "1" if period["enabled"] else "0",
            )
        ]

    async def update_ac_charge_times(
        self,
        charge_power: int,
        charge_stop_soc: int,
        mains_enabled: bool,
        periods: list[dict],
    ) -> None:
        """Update AC charge time periods for SPH/Mix device.

        Args:
            charge_power: Charge power limit (0-100 %)
            charge_stop_soc: Stop charging at this SOC level (0-100 %)
            mains_enabled: Whether AC (mains) charging is enabled
            periods: List of 3 dicts with keys start_time, end_time, enabled
        """
        if self.api_version == "v1":
            try:
                await self.hass.async_add_executor_job(
                    self.api.sph_write_ac_charge_times,
                    self.device_id,
                    charge_power,
                    charge_stop_soc,
                    mains_enabled,
                    periods,
                )
            except growattServer.GrowattV1ApiError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="api_error_with_code",
                    translation_placeholders={
                        "error": err.error_msg or str(err),
                        "code": str(err.error_code),
                    },
                ) from err
        else:
            # Classic (username/password) auth — same underlying mixSet endpoint,
            # addressed via positional params instead of the V1 named payload.
            params = [
                str(charge_power),
                str(charge_stop_soc),
                "1" if mains_enabled else "0",
                *self._encode_periods(periods),
            ]
            try:
                result = await self.hass.async_add_executor_job(
                    self.api.update_mix_inverter_setting,
                    self.device_id,
                    "mix_ac_charge_time_period",
                    params,
                )
            except (
                growattServer.GrowattError,
                RequestException,
                json.JSONDecodeError,
            ) as err:
                _LOGGER.debug("Write failed for %s: %s", self.device_id, err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="mix_write_failed",
                ) from err
            if not isinstance(result, dict) or result.get("success") is not True:
                _LOGGER.debug("Write rejected for %s: %r", self.device_id, result)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="mix_write_rejected",
                )

        if self.data:
            self.data["chargePowerCommand"] = charge_power
            self.data["wchargeSOCLowLimit"] = charge_stop_soc
            self.data["acChargeEnable"] = 1 if mains_enabled else 0
            for i, period in enumerate(periods, 1):
                self.data[f"forcedChargeTimeStart{i}"] = period["start_time"].strftime(
                    "%H:%M"
                )
                self.data[f"forcedChargeTimeStop{i}"] = period["end_time"].strftime(
                    "%H:%M"
                )
                self.data[f"forcedChargeStopSwitch{i}"] = 1 if period["enabled"] else 0
            self.async_set_updated_data(self.data)

    async def update_ac_discharge_times(
        self,
        discharge_power: int,
        discharge_stop_soc: int,
        periods: list[dict],
    ) -> None:
        """Update AC discharge time periods for SPH/Mix device.

        Args:
            discharge_power: Discharge power limit (0-100 %)
            discharge_stop_soc: Stop discharging at this SOC level (0-100 %)
            periods: List of 3 dicts with keys start_time, end_time, enabled
        """
        if self.api_version == "v1":
            try:
                await self.hass.async_add_executor_job(
                    self.api.sph_write_ac_discharge_times,
                    self.device_id,
                    discharge_power,
                    discharge_stop_soc,
                    periods,
                )
            except growattServer.GrowattV1ApiError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="api_error_with_code",
                    translation_placeholders={
                        "error": err.error_msg or str(err),
                        "code": str(err.error_code),
                    },
                ) from err
        else:
            # Same mixSet endpoint as charge; discharge has no mains-enable param.
            params = [
                str(discharge_power),
                str(discharge_stop_soc),
                *self._encode_periods(periods),
            ]
            try:
                result = await self.hass.async_add_executor_job(
                    self.api.update_mix_inverter_setting,
                    self.device_id,
                    "mix_ac_discharge_time_period",
                    params,
                )
            except (
                growattServer.GrowattError,
                RequestException,
                json.JSONDecodeError,
            ) as err:
                _LOGGER.debug("Write failed for %s: %s", self.device_id, err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="mix_write_failed",
                ) from err
            if not isinstance(result, dict) or result.get("success") is not True:
                _LOGGER.debug("Write rejected for %s: %r", self.device_id, result)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="mix_write_rejected",
                )

        if self.data:
            self.data["disChargePowerCommand"] = discharge_power
            self.data["wdisChargeSOCLowLimit"] = discharge_stop_soc
            for i, period in enumerate(periods, 1):
                self.data[f"forcedDischargeTimeStart{i}"] = period[
                    "start_time"
                ].strftime("%H:%M")
                self.data[f"forcedDischargeTimeStop{i}"] = period["end_time"].strftime(
                    "%H:%M"
                )
                self.data[f"forcedDischargeStopSwitch{i}"] = (
                    1 if period["enabled"] else 0
                )
            self.async_set_updated_data(self.data)

    async def read_ac_charge_times(self) -> dict:
        """Read AC charge time settings for SPH/Mix device."""
        if self.api_version == "v1":
            if not self.data:
                await self.async_refresh()
            return self.api.sph_read_ac_charge_times(
                self.device_id, settings_data=self.data
            )

        # getMixSetParams returns wchargeSOCLowLimit1/wchargeSOCLowLimit2 rather
        # than a single value; "2" is the one the app displays as the AC
        # charge schedule's stop SOC (verified against real hardware).
        settings = await self._fetch_classic_mix_settings(
            [
                "chargePowerCommand",
                "wchargeSOCLowLimit2",
                "acChargeEnable",
                *self._ac_period_keys("Charge"),
            ]
        )
        return {
            "charge_power": self._parse_ac_int(settings["chargePowerCommand"]),
            "charge_stop_soc": self._parse_ac_int(settings["wchargeSOCLowLimit2"]),
            "mains_enabled": self._parse_ac_int(settings["acChargeEnable"]) == 1,
            "periods": self._parse_ac_time_periods(settings, "Charge"),
        }

    async def read_ac_discharge_times(self) -> dict:
        """Read AC discharge time settings for SPH/Mix device."""
        if self.api_version == "v1":
            if not self.data:
                await self.async_refresh()
            return self.api.sph_read_ac_discharge_times(
                self.device_id, settings_data=self.data
            )

        # See the charge_stop_soc comment above — "2" is the variant the
        # app displays as the AC discharge schedule's stop SOC (not the
        # off-grid offGridDischargeSOC field).
        settings = await self._fetch_classic_mix_settings(
            [
                "disChargePowerCommand",
                "wdisChargeSOCLowLimit2",
                *self._ac_period_keys("Discharge"),
            ]
        )
        return {
            "discharge_power": self._parse_ac_int(settings["disChargePowerCommand"]),
            "discharge_stop_soc": self._parse_ac_int(
                settings["wdisChargeSOCLowLimit2"]
            ),
            "periods": self._parse_ac_time_periods(settings, "Discharge"),
        }
