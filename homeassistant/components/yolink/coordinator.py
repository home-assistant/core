"""YoLink DataUpdateCoordinator."""

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any, override

from yolink.abstract_client import YoLinkClinet
from yolink.device import YoLinkDevice
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)
from yolink.model import BRDP

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import ATTR_DEVICE_STATE, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass
class YoLinkEntryData:
    """Runtime data for a YoLink config entry."""

    client: YoLinkClinet
    device_coordinators: dict[str, YoLinkCoordinator]


type YoLinkConfigEntry = ConfigEntry[YoLinkEntryData]


class YoLinkCoordinator(DataUpdateCoordinator[dict]):
    """YoLink DataUpdateCoordinator."""

    config_entry: YoLinkConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: YoLinkConfigEntry,
        device: YoLinkDevice,
        paired_device: YoLinkDevice | None = None,
    ) -> None:
        """Init YoLink DataUpdateCoordinator.

        fetch state every 30 minutes base on yolink device heartbeat interval
        data is None before the first successful update, but we need to use
        data at first update
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=30),
        )
        self.device = device
        self.paired_device = paired_device

    @callback
    def async_handle_report(self, data: dict[str, Any]) -> None:
        """Update the coordinator from a device report."""
        self.async_set_updated_data(data)

    @override
    async def _async_update_data(self) -> dict:
        """Fetch device state."""
        try:
            async with asyncio.timeout(10):
                device_state_resp = await self.device.fetch_state()
                device_state = device_state_resp.data.get(ATTR_DEVICE_STATE)
                if self.paired_device is not None and device_state is not None:
                    paired_device_state_resp = await self.paired_device.fetch_state()
                    paired_device_state = paired_device_state_resp.data.get(
                        ATTR_DEVICE_STATE
                    )
                    if (
                        paired_device_state is not None
                        and ATTR_DEVICE_STATE in paired_device_state
                    ):
                        device_state[ATTR_DEVICE_STATE] = paired_device_state[
                            ATTR_DEVICE_STATE
                        ]
        except YoLinkAuthFailError as yl_auth_err:
            raise ConfigEntryAuthFailed from yl_auth_err
        except (YoLinkConnectionError, YoLinkClientError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="device_status_failed",
                translation_placeholders={"device_id": self.device.id},
            ) from err
        if device_state is not None:
            return device_state
        return {}

    async def async_execute(self, command: Awaitable[BRDP]) -> dict[str, Any]:
        """Execute a device command and handle API errors."""
        try:
            response = await command
        except YoLinkAuthFailError as yl_auth_err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(yl_auth_err) from yl_auth_err
        except (YoLinkConnectionError, YoLinkClientError) as err:
            raise HomeAssistantError(err) from err
        return response.data
