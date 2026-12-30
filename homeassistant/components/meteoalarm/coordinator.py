"""DataUpdateCoordinator for the MeteoAlarm integration."""

from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
from time import monotonic
from typing import Any, override

from meteoalarmapi import ServerError, UnexpectedError, WrongCountry
from meteoalarmapi.aio import AsyncMeteoalert, async_update_geocodes

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_LANGUAGE,
    CONF_LATITUDE,
    CONF_LONGITUDE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from .const import (
    AREA_SEPARATOR,
    CONF_GEOCODES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    DOMAIN,
    ISSUE_PARTIAL_PROVINCE,
    PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=5)
# In seconds. Kept short, as reusing the data also restarts the update interval
MIN_FETCH_INTERVAL = 60

type MeteoAlarmConfigEntry = ConfigEntry[MeteoAlarmCoordinator]


def partial_province_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue for an entry's partial region name."""
    return f"{ISSUE_PARTIAL_PROVINCE}_{entry_id}"


def monitored_area(data: Mapping[str, Any]) -> tuple[Any, ...]:
    """Return what identifies the region or location an entry is for."""
    return tuple(
        data.get(key)
        for key in (CONF_COUNTRY, CONF_PROVINCE, CONF_LATITUDE, CONF_LONGITUDE)
    )


def create_client(
    hass: HomeAssistant, data: Mapping[str, Any], partial: bool = False
) -> AsyncMeteoalert:
    """Return a client for an entry's region name or location."""
    location: dict[str, Any] = {}
    if CONF_LATITUDE in data:
        location = {
            "latitude": data[CONF_LATITUDE],
            "longitude": data[CONF_LONGITUDE],
            "geocodes": data.get(CONF_GEOCODES),
        }
    return AsyncMeteoalert(
        data[CONF_COUNTRY],
        data.get(CONF_PROVINCE),
        data[CONF_LANGUAGE],
        **location,
        session=async_get_clientsession(hass),
        partial=partial,
    )


def _is_current(alert: dict[str, Any], now: datetime) -> bool:
    """Return whether an alert hasn't expired yet.

    CAP makes expires optional: an alert without one has no known end, so it
    stays current.
    """
    if (raw_expires := alert.get("expires")) is None:
        return True
    expires = dt_util.parse_datetime(raw_expires)
    return expires is not None and expires > now


def _clean_alert(alert: dict[str, Any]) -> dict[str, Any]:
    """Return an alert without surrogate characters, which JSON can't encode."""
    return {
        key: (
            value.encode("utf-8", errors="replace").decode("utf-8")
            if isinstance(value, str)
            else value
        )
        for key, value in alert.items()
    }


class MeteoAlarmCoordinator(DataUpdateCoordinator[list[dict[str, Any]]]):
    """Fetch the alerts for a region or a location from MeteoAlarm.

    Since meteoalarmapi 0.7.0 a region matches only a whole area name. Until
    an entry's name has matched as a whole, the client also matches the areas
    whose names contain it, as before, and a repair issue asks which area is
    meant.
    """

    config_entry: MeteoAlarmConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MeteoAlarmConfigEntry,
        api: AsyncMeteoalert,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.api = api
        self._area = monitored_area(config_entry.data)
        self._last_fetch: float | None = None

    @override
    async def _async_update_data(self) -> list[dict[str, Any]]:
        """Fetch every alert, most severe first, unless the data is recent."""
        if (
            self.last_update_success
            and self._last_fetch is not None
            and monotonic() - self._last_fetch < MIN_FETCH_INTERVAL
        ):
            return self.data
        try:
            if CONF_LATITUDE in self.config_entry.data:
                await self._async_refresh_geocodes()
            alerts = await self.api.async_get_alerts()
        except (ServerError, UnexpectedError, WrongCountry) as err:
            _LOGGER.debug("Could not update the MeteoAlarm warnings: %s", err)
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from err
        if self._area_changed():
            return alerts
        if self.api.partial and self.api.province_matched:
            # The name is a whole area name or a code: from the next update,
            # leave out the areas whose names contain it
            self._confirm_province()
        # A fetch that was running when the repair confirmed the name still
        # used partial matching
        if (
            self.api.partial
            and self.api.partial_areas
            and not self.config_entry.data.get(CONF_PROVINCE_CONFIRMED, False)
        ):
            self._async_raise_partial_province_issue()
        self._last_fetch = monotonic()
        return alerts

    def _area_changed(self) -> bool:
        """Return whether the entry was changed to another area during an update.

        A reload doesn't cancel an update started by the get_warnings action,
        and what it found is for the old area, so it mustn't be stored.
        """
        return monitored_area(self.config_entry.data) != self._area

    def current_alerts(self) -> list[dict[str, Any]]:
        """Return the alerts that haven't expired yet, most severe first."""
        now = dt_util.utcnow()
        return [_clean_alert(alert) for alert in self.data if _is_current(alert, now)]

    async def async_update_geocodes(self, outdated: bool = False) -> None:
        """Update the EMMA_ID areas containing the entry's point, and store them.

        Most feeds give areas only as EMMA_ID codes, without an outline, so a
        location matches those through the codes of the areas containing it.
        The library downloads MeteoAlarm's outlines only for a new point or a
        new version, and looks for one at most once a month, or once a day
        when outdated. Raises ServerError or UnexpectedError.
        """
        entry = self.config_entry
        stored = entry.data.get(CONF_GEOCODES)
        geocodes = await async_update_geocodes(
            async_get_clientsession(self.hass),
            entry.data[CONF_LATITUDE],
            entry.data[CONF_LONGITUDE],
            stored,
            outdated=outdated,
        )
        self.api.geocodes = geocodes
        if geocodes != stored and not self._area_changed():
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_GEOCODES: geocodes}
            )

    async def _async_refresh_geocodes(self) -> None:
        """Keep the areas up to date, sooner when the feed had a code not in them.

        The library returns the stored areas at once while they're fresh. On
        an error they're kept, and the next update tries again.
        """
        try:
            await self.async_update_geocodes(outdated=self.api.geocodes_outdated)
        except (ServerError, UnexpectedError) as err:
            _LOGGER.debug("Could not update the MeteoAlarm areas: %s", err)

    def _confirm_province(self) -> None:
        """Remember the region name matches as a whole, and drop any repair issue."""
        entry = self.config_entry
        self.api.partial = False
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PROVINCE_CONFIRMED: True}
        )
        ir.async_delete_issue(
            self.hass, DOMAIN, partial_province_issue_id(entry.entry_id)
        )

    def _async_raise_partial_province_issue(self) -> None:
        """Raise or update the repair issue, with every area seen so far.

        The feed only lists areas with a warning, so the areas are kept from
        one update to the next, and across restarts.
        """
        entry = self.config_entry
        issue_id = partial_province_issue_id(entry.entry_id)
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, issue_id)
        areas = (
            str(issue.data["areas"]).split(AREA_SEPARATOR)
            if issue and issue.data
            else []
        )
        known = {area.casefold() for area in areas}
        areas += [
            area for area in self.api.partial_areas if area.casefold() not in known
        ]
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION,
            config_entry_id=entry.entry_id,
            data={
                "entry_id": entry.entry_id,
                "areas": AREA_SEPARATOR.join(areas),
                CONF_COUNTRY: entry.data[CONF_COUNTRY],
                CONF_PROVINCE: entry.data[CONF_PROVINCE],
            },
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PARTIAL_PROVINCE,
            translation_placeholders={"province": entry.data[CONF_PROVINCE]},
        )
