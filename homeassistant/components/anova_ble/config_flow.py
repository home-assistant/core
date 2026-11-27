"""Config flow for the Anova BLE integration."""

import logging
from typing import TYPE_CHECKING, Any, override

from bluetooth_data_tools import human_readable_name
import probatio

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers.device_registry import format_mac

from .client import LOCAL_NAME_PREFIX, SERVICE_UUID, AnovaBLE, AnovaBLEError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _may_be_anova(discovery_info: BluetoothServiceInfoBleak) -> bool:
    """Return whether a device is worth offering; setup confirms by talking to it."""
    return discovery_info.connectable and (
        discovery_info.name.startswith(LOCAL_NAME_PREFIX)
        or SERVICE_UUID in discovery_info.service_uuids
    )


def _title(discovery_info: BluetoothServiceInfoBleak) -> str:
    return human_readable_name(None, discovery_info.name, discovery_info.address)


async def _async_validate(discovery_info: BluetoothServiceInfoBleak) -> None:
    """Read the state once to check this is an Anova, then free the connection."""
    client = AnovaBLE(discovery_info.device)
    try:
        await client.async_get_state()
    finally:
        await client.async_disconnect()


class AnovaBLEConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Anova BLE."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle the bluetooth discovery step."""
        await self.async_set_unique_id(format_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered cooker."""
        if TYPE_CHECKING:
            assert self._discovery_info is not None
        if user_input is None:
            return self.async_show_form(
                step_id="bluetooth_confirm",
                description_placeholders=self.context["title_placeholders"],
            )
        try:
            await _async_validate(self._discovery_info)
        except AnovaBLEError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected error while setting up an Anova")
            return self.async_abort(reason="unknown")
        return self.async_create_entry(
            title=self.context["title_placeholders"]["name"],
            data={CONF_ADDRESS: self._discovery_info.address},
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a nearby cooker."""
        errors: dict[str, str] = {}

        if user_input is not None:
            discovery_info = self._discovered_devices[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(
                format_mac(discovery_info.address), raise_on_progress=False
            )
            self._abort_if_unique_id_configured()
            try:
                await _async_validate(discovery_info)
            except AnovaBLEError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error while setting up an Anova")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=_title(discovery_info),
                    data={CONF_ADDRESS: discovery_info.address},
                )

        current_addresses = self._async_current_ids(include_ignore=False)
        for discovery_info in async_discovered_service_info(self.hass):
            if format_mac(
                discovery_info.address
            ) not in current_addresses and _may_be_anova(discovery_info):
                self._discovered_devices[discovery_info.address] = discovery_info

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): probatio.In(
                        {
                            address: _title(info)
                            for address, info in self._discovered_devices.items()
                        }
                    ),
                }
            ),
            errors=errors,
        )
