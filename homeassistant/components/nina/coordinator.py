"""DataUpdateCoordinator for the nina integration."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
import re
from typing import override

from pynina import ApiError, Nina, RegionUpdate, Warning

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_AREA_FILTER,
    CONF_FILTERS,
    CONF_HEADLINE_FILTER,
    CONF_REGIONS,
    DEFAULT_AREA_FILTER,
    DEFAULT_HEADLINE_FILTER,
    DOMAIN,
    LOGGER,
    SCAN_INTERVAL,
)

type NinaConfigEntry = ConfigEntry[NINADataUpdateCoordinator]


@dataclass
class NinaWarningData:
    """Class to hold the warning data."""

    id: str
    headline: str
    description: str
    sender: str
    severity: str | None
    recommended_actions: str
    affected_areas_short: str
    affected_areas: str
    more_info_url: str
    sent: datetime | None
    start: datetime | None
    expires: datetime | None
    is_valid: bool


class NINADataUpdateCoordinator(
    DataUpdateCoordinator[dict[str, list[NinaWarningData]]]
):
    """Class to manage fetching NINA data API."""

    config_entry: NinaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: NinaConfigEntry,
    ) -> None:
        """Initialize."""
        self._nina: Nina = Nina(async_get_clientsession(hass))

        filters = config_entry.options.get(CONF_FILTERS, {})
        self.headline_filter: str = filters.get(
            CONF_HEADLINE_FILTER, DEFAULT_HEADLINE_FILTER
        )
        self.area_filter: str = filters.get(CONF_AREA_FILTER, DEFAULT_AREA_FILTER)

        regions: dict[str, str] = config_entry.data[CONF_REGIONS]
        for region in regions:
            self._nina.add_region(region)

        self._logged_warning_errors: set[tuple[str, str]] = set()
        self._logged_region_errors: set[str] = set()
        self._failed_regions: frozenset[str] = frozenset()

        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )

    @property
    def failed_regions(self) -> frozenset[str]:
        """Return the regions whose last fetch failed."""
        return self._failed_regions

    def _log_region_error(self, region_id: str, error: ApiError) -> None:
        """Log a region error once as info, then as debug."""
        log = LOGGER.debug if region_id in self._logged_region_errors else LOGGER.info
        log("Could not fetch region %s: %s", region_id, error)

    @staticmethod
    def _log_region_recovered(region_id: str) -> None:
        """Log a region recovery."""
        LOGGER.info("Region %s is available again", region_id)

    def _log_warning_error(
        self, region_id: str, warning_id: str, error: ApiError
    ) -> None:
        """Log a warning error once as warning, then as debug."""
        error_key = (region_id, warning_id)
        log = (
            LOGGER.debug if error_key in self._logged_warning_errors else LOGGER.warning
        )
        log(
            "Could not fetch full warning %s for region %s: %s",
            warning_id,
            region_id,
            error,
        )

    @override
    async def _async_update_data(self) -> dict[str, list[NinaWarningData]]:
        """Update data."""
        async with asyncio.timeout(10):
            updates = await self._nina.update()
            successful_updates: dict[str, RegionUpdate] = {}
            failed_updates: list[tuple[str, ApiError]] = []
            fatal_errors: list[ApiError] = []
            for region_id, region_update in updates.items():
                if region_update.error is not None:
                    failed_updates.append((region_id, region_update.error))
                    if (
                        getattr(region_update.error, "status_code", None)
                        != HTTPStatus.NOT_FOUND
                    ):
                        fatal_errors.append(region_update.error)
                    continue
                successful_updates[region_id] = region_update

            if not successful_updates and fatal_errors:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="update_failed",
                ) from fatal_errors[0]

            current_warning_errors: set[tuple[str, str]] = set()
            current_region_errors: set[str] = set()

            for region_id, error in failed_updates:
                current_region_errors.add(region_id)
                self._log_region_error(region_id, error)
            for region_id in self._logged_region_errors - current_region_errors:
                self._log_region_recovered(region_id)
            for region_id, region_update in successful_updates.items():
                for warning_id, error in region_update.warning_errors.items():
                    current_warning_errors.add((region_id, warning_id))
                    self._log_warning_error(region_id, warning_id, error)

            self._logged_warning_errors = current_warning_errors
            self._logged_region_errors = current_region_errors
            self._failed_regions = frozenset(current_region_errors)

            data = self._parse_data(successful_updates)
            for region_id in current_region_errors:
                data[region_id] = []
            return data

    @staticmethod
    def _remove_duplicate_warnings(warnings: list[Warning]) -> list[Warning]:
        """Remove warnings with the same title and expires timestamp in a region."""
        filtered_warnings: list[Warning] = []
        processed_details: list[tuple[str, datetime | None]] = []

        for raw_warn in warnings:
            if (raw_warn.headline, raw_warn.expires) in processed_details:
                continue

            processed_details.append((raw_warn.headline, raw_warn.expires))
            filtered_warnings.append(raw_warn)

        return filtered_warnings

    def _parse_data(
        self, updates: dict[str, RegionUpdate]
    ) -> dict[str, list[NinaWarningData]]:
        """Parse warning data."""

        return_data: dict[str, list[NinaWarningData]] = {}

        for region_id, region_update in updates.items():
            warnings_for_regions: list[NinaWarningData] = []

            for raw_warn in self._remove_duplicate_warnings(region_update.warnings):
                if re.search(
                    self.headline_filter, raw_warn.headline, flags=re.IGNORECASE
                ):
                    LOGGER.debug(
                        "Ignore warning (%s) by headline filter (%s) with headline: %s",
                        raw_warn.id,
                        self.headline_filter,
                        raw_warn.headline,
                    )
                    continue

                affected_areas_string: str = ", ".join(
                    [str(area) for area in raw_warn.affected_areas]
                )

                if not re.search(
                    self.area_filter, affected_areas_string, flags=re.IGNORECASE
                ):
                    LOGGER.debug(
                        "Ignore warning (%s) by area filter (%s) with area: %s",
                        raw_warn.id,
                        self.area_filter,
                        affected_areas_string,
                    )
                    continue

                shortened_affected_areas: str = (
                    affected_areas_string[0:250] + "..."
                    if len(affected_areas_string) > 250
                    else affected_areas_string
                )

                severity = (
                    None
                    if raw_warn.severity.lower() == "unknown"
                    else raw_warn.severity
                )

                warning_data: NinaWarningData = NinaWarningData(
                    raw_warn.id,
                    raw_warn.headline,
                    raw_warn.description or "",
                    raw_warn.sender or "",
                    severity,
                    " ".join([str(action) for action in raw_warn.recommended_actions]),
                    shortened_affected_areas,
                    affected_areas_string,
                    raw_warn.web or "",
                    raw_warn.sent,
                    raw_warn.start,
                    raw_warn.expires,
                    raw_warn.is_valid,
                )
                warnings_for_regions.append(warning_data)

            return_data[region_id] = warnings_for_regions

        return return_data
