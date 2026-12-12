"""DataUpdateCoordinator for slide_local integration."""

from datetime import timedelta
import logging
from typing import Any, override

from goslideapi.goslideapi import (
    AuthenticationFailed,
    ClientConnectionError,
    ClientTimeoutError,
    DigestAuthCalcError,
    GoSlideLocal as SlideLocalApi,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    STATE_CLOSED,
    STATE_CLOSING,
    STATE_OPEN,
    STATE_OPENING,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_INVERT_POSITION, DEFAULT_OFFSET, DOMAIN
from .repairs import create_device_mismatch_issue, delete_device_mismatch_issue

_LOGGER = logging.getLogger(__name__)

type SlideConfigEntry = ConfigEntry[SlideCoordinator]


class SlideCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Get and update the latest data."""

    config_entry: SlideConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: SlideConfigEntry) -> None:
        """Initialize the data object."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Slide",
            update_interval=timedelta(seconds=15),
        )
        self.slide = SlideLocalApi()
        self.api_version = config_entry.data[CONF_API_VERSION]
        self.mac = format_mac(config_entry.data[CONF_MAC])
        self.host = config_entry.data[CONF_HOST]
        self.password = (
            config_entry.data[CONF_PASSWORD] if self.api_version == 1 else ""
        )

    @override
    async def _async_setup(self) -> None:
        """Do initialization logic for Slide coordinator."""
        _LOGGER.debug("Initializing Slide coordinator")

        await self.slide.slide_add(
            self.host,
            self.password,
            self.api_version,
        )

        _LOGGER.debug("Slide coordinator initialized")

    async def async_validate_device(self) -> None:
        """Verify the configured host still responds as the configured Slide."""
        try:
            await self._async_get_data()
        except HomeAssistantError as err:
            self.async_set_update_error(err)
            raise

    async def _async_get_data(self) -> dict[str, Any]:
        """Fetch data and verify the configured device identity."""
        try:
            data = await self.slide.slide_info(self.host)
        except (
            ClientConnectionError,
            AuthenticationFailed,
            ClientTimeoutError,
            DigestAuthCalcError,
        ) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_error",
            ) from ex

        if data is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_error",
            )

        actual_mac = format_mac(data["mac"])
        if actual_mac != self.mac:
            create_device_mismatch_issue(
                self.hass,
                self.config_entry,
                self.host,
                self.mac,
                actual_mac,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_mismatch",
                translation_placeholders={
                    "actual_mac": actual_mac,
                    "expected_mac": self.mac,
                    "host": self.host,
                },
            )

        delete_device_mismatch_issue(self.hass, self.config_entry)
        return data

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update the data from the Slide device."""
        _LOGGER.debug("Start data update")

        try:
            data = await self._async_get_data()
        except HomeAssistantError as ex:
            raise UpdateFailed(
                translation_domain=ex.translation_domain or DOMAIN,
                translation_key=ex.translation_key or "update_error",
                translation_placeholders=ex.translation_placeholders,
            ) from ex

        if "pos" in data:
            if self.data is None:
                oldpos = None
            else:
                oldpos = self.data.get("pos")

            data["pos"] = max(0, min(1, data["pos"]))

            if not self.config_entry.options.get(CONF_INVERT_POSITION, False):
                # For slide 0->open, 1->closed; for HA 0->closed, 1->open
                # Value has therefore to be inverted,
                # unless CONF_INVERT_POSITION is true
                data["pos"] = 1 - data["pos"]

            if oldpos is None or oldpos == data["pos"]:
                data["state"] = (
                    STATE_CLOSED if data["pos"] < DEFAULT_OFFSET else STATE_OPEN
                )
            elif oldpos > data["pos"]:
                data["state"] = (
                    STATE_CLOSED if data["pos"] <= DEFAULT_OFFSET else STATE_CLOSING
                )
            else:
                data["state"] = (
                    STATE_OPEN if data["pos"] >= (1 - DEFAULT_OFFSET) else STATE_OPENING
                )

        _LOGGER.debug("Data successfully updated: %s", data)

        return data
