"""Coordinator for the Moehlenhoff Alpha2."""

import asyncio
from collections import defaultdict
from datetime import timedelta
import logging
from typing import override

import aiohttp
from moehlenhoff_alpha2 import Alpha2Base

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=60)

type Alpha2ConfigEntry = ConfigEntry[Alpha2BaseCoordinator]


class Alpha2BaseCoordinator(DataUpdateCoordinator[dict[str, dict]]):
    """Keep the base instance in one place and centralize the update."""

    config_entry: Alpha2ConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: Alpha2ConfigEntry, base: Alpha2Base
    ) -> None:
        """Initialize Alpha2Base data updater."""
        self.base = base
        self._heat_area_locks: defaultdict[str, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        self._heat_area_write_revisions: dict[tuple[str, str], int] = {}
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name="alpha2_base",
            update_interval=UPDATE_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> dict[str, dict[str, dict]]:
        """Fetch the latest data from the source."""
        heat_areas_before_update = (
            {
                heat_area_id: heat_area.copy()
                for heat_area_id, heat_area in self.data["heat_areas"].items()
            }
            if self.data is not None
            else {}
        )
        write_revisions_before_update = self._heat_area_write_revisions.copy()
        await self.base.update_data()
        data = {
            "heat_areas": {ha["ID"]: ha for ha in self.base.heat_areas if ha.get("ID")},
            "heat_controls": {
                hc["ID"]: hc for hc in self.base.heat_controls if hc.get("ID")
            },
            "io_devices": {io["ID"]: io for io in self.base.io_devices if io.get("ID")},
        }
        if self.data is not None:
            for heat_area_id, heat_area in self.data["heat_areas"].items():
                if (updated_heat_area := data["heat_areas"].get(heat_area_id)) is None:
                    continue
                previous_heat_area = heat_areas_before_update.get(heat_area_id, {})
                for attribute, value in heat_area.items():
                    if (
                        attribute not in previous_heat_area
                        or previous_heat_area[attribute] != value
                    ):
                        updated_heat_area[attribute] = value
            for key, revision in self._heat_area_write_revisions.items():
                if revision == write_revisions_before_update.get(key, 0):
                    continue
                heat_area_id, attribute = key
                heat_area = self.data["heat_areas"].get(heat_area_id)
                updated_heat_area = data["heat_areas"].get(heat_area_id)
                if (
                    heat_area is not None
                    and attribute in heat_area
                    and updated_heat_area is not None
                ):
                    updated_heat_area[attribute] = heat_area[attribute]

        return data

    def get_cooling(self) -> bool:
        """Return if cooling mode is enabled."""
        return self.base.cooling

    async def async_set_cooling(self, enabled: bool) -> None:
        """Enable or disable cooling mode."""
        await self.base.set_cooling(enabled)
        self.async_update_listeners()

    async def async_set_target_temperature(
        self, heat_area_id: str, target_temperature: float
    ) -> None:
        """Set the target temperature of the given heat area."""
        async with self._heat_area_locks[heat_area_id]:
            _LOGGER.debug(
                "Setting target temperature of heat area %s to %0.1f",
                heat_area_id,
                target_temperature,
            )

            update_data: dict[str, float | int] = {"T_TARGET": target_temperature}
            if (
                active_temperature_attribute := self._get_active_temperature_attribute(
                    heat_area_id
                )
            ) is not None:
                update_data[active_temperature_attribute] = target_temperature

            await self._async_set_heat_area_attributes(heat_area_id, update_data)

    def _get_active_temperature_attribute(
        self, heat_area_id: str, *, heat_area_mode: int | None = None
    ) -> str | None:
        """Return the active day/night temperature attribute for a heat area."""
        if heat_area_mode is None:
            heat_area_mode = self.data["heat_areas"][heat_area_id]["HEATAREA_MODE"]
        is_cooling = self.get_cooling()
        if heat_area_mode == 1:
            return "T_COOL_DAY" if is_cooling else "T_HEAT_DAY"
        if heat_area_mode == 2:
            return "T_COOL_NIGHT" if is_cooling else "T_HEAT_NIGHT"
        return None

    async def async_set_heat_area_attributes(
        self, heat_area_id: str, attributes: dict[str, float | int]
    ) -> None:
        """Set attributes of the given heat area."""
        async with self._heat_area_locks[heat_area_id]:
            await self._async_set_heat_area_attributes(heat_area_id, attributes)

    async def _async_set_heat_area_attributes(
        self, heat_area_id: str, attributes: dict[str, float | int]
    ) -> None:
        """Set heat-area attributes while its room lock is held."""
        heat_area = self.data["heat_areas"][heat_area_id]
        minimum = attributes.get("T_TARGET_MIN", heat_area.get("T_TARGET_MIN", 0))
        maximum = attributes.get("T_TARGET_MAX", heat_area.get("T_TARGET_MAX", 30))
        if minimum > maximum:
            raise HomeAssistantError(
                "The minimum target temperature must not exceed the maximum"
            )

        update_attributes = attributes.copy()
        active_temperature_attribute = self._get_active_temperature_attribute(
            heat_area_id
        )
        if (
            active_temperature_attribute is not None
            and active_temperature_attribute in update_attributes
            and "T_TARGET" not in update_attributes
        ):
            update_attributes["T_TARGET"] = update_attributes[
                active_temperature_attribute
            ]

        if "T_TARGET" in update_attributes and not (
            minimum <= update_attributes["T_TARGET"] <= maximum
        ):
            raise HomeAssistantError(
                "The target temperature must be within the current limits"
            )

        try:
            await self.base.update_heat_area(heat_area_id, update_attributes)
        except (aiohttp.ClientError, TimeoutError) as http_err:
            raise HomeAssistantError(
                "Failed to set heat area settings, communication error with alpha2 base"
            ) from http_err

        self.data["heat_areas"][heat_area_id].update(update_attributes)
        for attribute in update_attributes:
            key = heat_area_id, attribute
            self._heat_area_write_revisions[key] = (
                self._heat_area_write_revisions.get(key, 0) + 1
            )
        self.async_update_listeners()

    async def async_set_heat_area_mode(
        self, heat_area_id: str, heat_area_mode: int
    ) -> None:
        """Set the mode of the given heat area."""
        # HEATAREA_MODE: 0=Auto, 1=Tag, 2=Nacht
        if heat_area_mode not in (0, 1, 2):
            raise ValueError(f"Invalid heat area mode: {heat_area_mode}")
        async with self._heat_area_locks[heat_area_id]:
            heat_area = self.data["heat_areas"][heat_area_id]
            active_temperature_attribute = self._get_active_temperature_attribute(
                heat_area_id, heat_area_mode=heat_area_mode
            )
            target_temperature = None
            if active_temperature_attribute is not None:
                target_temperature = heat_area[active_temperature_attribute]
                minimum = heat_area.get("T_TARGET_MIN", 0)
                maximum = heat_area.get("T_TARGET_MAX", 30)
                if target_temperature < minimum or target_temperature > maximum:
                    raise HomeAssistantError(
                        "The target temperature must be within the current limits"
                    )

            _LOGGER.debug(
                "Setting mode of heat area %s to %d",
                heat_area_id,
                heat_area_mode,
            )
            try:
                await self.base.update_heat_area(
                    heat_area_id, {"HEATAREA_MODE": heat_area_mode}
                )
            except aiohttp.ClientError as http_err:
                raise HomeAssistantError(
                    "Failed to set heat area mode, communication error with alpha2 base"
                ) from http_err

            heat_area = self.data["heat_areas"][heat_area_id]
            heat_area["HEATAREA_MODE"] = heat_area_mode
            updated_attributes: dict[str, float | int] = {
                "HEATAREA_MODE": heat_area_mode
            }
            if active_temperature_attribute := self._get_active_temperature_attribute(
                heat_area_id, heat_area_mode=heat_area_mode
            ):
                target_temperature = heat_area[active_temperature_attribute]
                heat_area["T_TARGET"] = target_temperature
                updated_attributes["T_TARGET"] = target_temperature

            for attribute in updated_attributes:
                key = heat_area_id, attribute
                self._heat_area_write_revisions[key] = (
                    self._heat_area_write_revisions.get(key, 0) + 1
                )

            self.async_update_listeners()
