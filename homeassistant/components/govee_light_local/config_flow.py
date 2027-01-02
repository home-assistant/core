"""Config flow for Govee light local."""

import logging
from typing import Any, override

from govee_local_api import GoveeDevice
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_DEVICE, CONF_IP_ADDRESS, CONF_MODEL
from homeassistant.core import HomeAssistant

from .const import CONF_FINGERPRINT, CONF_LEGACY_LAMPS, DOMAIN
from .coordinator import (
    NoListeningAddressesError,
    async_acquire_coordinator,
    async_release_coordinator,
)

_LOGGER = logging.getLogger(__name__)


async def _async_scan(hass: HomeAssistant) -> list[GoveeDevice]:
    """Return the answering lamps that can get an entry."""

    # A second controller would take replies away from the one the set up
    # entries share, so the scan goes through that one.
    try:
        coordinator = await async_acquire_coordinator(hass)
    except NoListeningAddressesError:
        _LOGGER.debug("No enabled IPv4 addresses to listen on")
        return []
    except OSError as ex:
        _LOGGER.error("Start failed, errno: %d", ex.errno)
        return []

    try:
        devices = await coordinator.async_scan()
    except OSError as ex:
        _LOGGER.error("Scan failed, errno: %d", ex.errno)
        return []
    finally:
        await async_release_coordinator(hass, coordinator)

    # Lamps of the entry for every lamp get their entry from it.
    pending = {
        fingerprint
        for entry in hass.config_entries.async_entries(DOMAIN)
        for fingerprint in entry.data.get(CONF_LEGACY_LAMPS, {})
    }
    return [device for device in devices if device.fingerprint not in pending]


class GoveeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Govee light local."""

    VERSION = 2

    _devices: dict[str, GoveeDevice]

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Scan for lamps and let the user pick one."""
        if user_input is not None:
            device = self._devices[user_input[CONF_DEVICE]]
            await self.async_set_unique_id(device.fingerprint)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=device.sku, data={CONF_IP_ADDRESS: device.ip}
            )

        self._devices = {
            device.fingerprint: device for device in await _async_scan(self.hass)
        }
        if not self._devices:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_DEVICE): probatio.In(
                        {
                            fingerprint: f"{device.sku} ({device.ip})"
                            for fingerprint, device in self._devices.items()
                        }
                    )
                }
            ),
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Add a lamp that the entry for every lamp had already set up."""
        await self.async_set_unique_id(import_data[CONF_FINGERPRINT])
        # The address is not known for a lamp that has not answered yet.
        if (ip_address := import_data[CONF_IP_ADDRESS]) is not None:
            self._abort_if_unique_id_configured(updates={CONF_IP_ADDRESS: ip_address})
        else:
            self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=import_data[CONF_MODEL],
            data={CONF_IP_ADDRESS: ip_address},
        )
