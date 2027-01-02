"""Config flow for Govee light local."""

import asyncio
import logging
from typing import TYPE_CHECKING, Any, override

from govee_local_api import GoveeDevice
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_DEVICE, CONF_IP_ADDRESS, CONF_MODEL
from homeassistant.core import HomeAssistant
from homeassistant.util.network import is_ipv4_address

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


async def _async_probe_device(
    hass: HomeAssistant, ip_address: str
) -> GoveeDevice | None:
    """Return the lamp answering at the address, if any."""
    try:
        coordinator = await async_acquire_coordinator(hass)
    except NoListeningAddressesError, OSError:
        return None
    try:
        return await coordinator.async_probe(ip_address)
    finally:
        await async_release_coordinator(hass, coordinator)


class GoveeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Govee light local."""

    VERSION = 2

    _devices: dict[str, GoveeDevice]
    _scan_task: asyncio.Task[list[GoveeDevice]] | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user search the network or enter the address of a lamp."""
        return self.async_show_menu(step_id="user", menu_options=["scan", "manual"])

    async def async_step_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Scan for lamps."""
        if self._scan_task is None:
            self._scan_task = self.hass.async_create_task(_async_scan(self.hass))
        if not self._scan_task.done():
            return self.async_show_progress(
                step_id="scan", progress_action="scan", progress_task=self._scan_task
            )
        return self.async_show_progress_done(next_step_id="scan_done")

    async def async_step_scan_done(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the lamps the scan found."""
        if TYPE_CHECKING:
            assert self._scan_task is not None
        self._devices = {
            device.fingerprint: device for device in self._scan_task.result()
        }
        if not self._devices:
            return self.async_abort(reason="no_devices_found")
        return await self.async_step_pick_device()

    async def async_step_pick_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of the lamps the scan found."""
        if user_input is not None:
            device = self._devices[user_input[CONF_DEVICE]]
            await self.async_set_unique_id(device.fingerprint)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=device.sku, data={CONF_IP_ADDRESS: device.ip}
            )

        return self.async_show_form(
            step_id="pick_device",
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

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the lamp at an address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            ip_address = user_input[CONF_IP_ADDRESS]
            if not is_ipv4_address(ip_address):
                errors[CONF_IP_ADDRESS] = "invalid_host"
            elif (device := await _async_probe_device(self.hass, ip_address)) is None:
                errors[CONF_IP_ADDRESS] = "cannot_connect"
            else:
                await self.async_set_unique_id(device.fingerprint)
                self._abort_if_unique_id_configured(
                    updates={CONF_IP_ADDRESS: ip_address}
                )
                return self.async_create_entry(
                    title=device.sku, data={CONF_IP_ADDRESS: ip_address}
                )

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(CONF_IP_ADDRESS): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address of a lamp."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            ip_address = user_input[CONF_IP_ADDRESS]
            if not is_ipv4_address(ip_address):
                errors[CONF_IP_ADDRESS] = "invalid_host"
            elif (device := await _async_probe_device(self.hass, ip_address)) is None:
                errors[CONF_IP_ADDRESS] = "cannot_connect"
            else:
                await self.async_set_unique_id(
                    device.fingerprint, raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_IP_ADDRESS: ip_address}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(CONF_IP_ADDRESS): str}),
                user_input or entry.data,
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Add a lamp that the entry for every lamp had already set up."""
        await self.async_set_unique_id(import_data[CONF_FINGERPRINT])
        self._abort_if_unique_id_configured()
        # The address is not known for a lamp that has not answered yet.
        return self.async_create_entry(
            title=import_data[CONF_MODEL],
            data={CONF_IP_ADDRESS: None},
        )
