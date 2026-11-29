"""DataUpdateCoordinator for the MeteoAlarm integration."""

from datetime import timedelta
import logging
from typing import Any, override

from meteoalarmapi import Meteoalert, ServerError, UnexpectedError, WrongCountry

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)

from .const import (
    AREA_SEPARATOR,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    DOMAIN,
    ISSUE_PARTIAL_PROVINCE,
    PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=5)

type MeteoAlarmConfigEntry = ConfigEntry[MeteoAlarmCoordinator]


def partial_province_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue for an entry's partial region name."""
    return f"{ISSUE_PARTIAL_PROVINCE}_{entry_id}"


class MeteoAlarmCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch the most severe alert for a region from MeteoAlarm.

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
        api: Meteoalert,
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

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the most severe alert, or an empty dict when there is none."""
        try:
            alert = await self.hass.async_add_executor_job(self.api.get_alert)
            if self.api.partial and self.api.province_matched:
                # The name is a whole area name or a code: fetch again without
                # the areas whose names contain it
                self._confirm_province()
                alert = await self.hass.async_add_executor_job(self.api.get_alert)
        except (ServerError, UnexpectedError, WrongCountry) as err:
            raise UpdateFailedUnreachable(
                f"Error fetching MeteoAlarm data: {err}"
            ) from err
        # A fetch that was running when the repair confirmed the name still
        # used partial matching
        if (
            self.api.partial
            and self.api.partial_areas
            and not self.config_entry.data.get(CONF_PROVINCE_CONFIRMED, False)
        ):
            self._async_raise_partial_province_issue()
        return alert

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
            data={"entry_id": entry.entry_id, "areas": AREA_SEPARATOR.join(areas)},
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PARTIAL_PROVINCE,
            translation_placeholders={"province": entry.data[CONF_PROVINCE]},
        )
