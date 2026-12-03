"""Config flow for Bluetooth LE Tracker."""

import re
from typing import Any, override
from uuid import UUID

import probatio

from homeassistant.components import bluetooth
from homeassistant.components.device_tracker.const import CONF_TRACK_NEW
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import DOMAIN, SUBENTRY_DEVICE


def _scanner_schema() -> probatio.Schema:
    return probatio.Schema({probatio.Required(CONF_TRACK_NEW, default=False): bool})


def _normalize_address(address: str) -> str | None:
    address = address.strip()
    if re.fullmatch(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", address):
        return format_mac(address.replace("-", ":")).upper()
    try:
        return str(UUID(address)).upper()
    except ValueError:
        return None


class BluetoothLETrackerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure the Bluetooth LE scanner."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the scanner options flow."""
        return BluetoothLETrackerOptionsFlow()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return supported device subentries."""
        return {SUBENTRY_DEVICE: BluetoothLEDeviceFlow}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the scanner."""
        self._async_abort_entries_match()
        if user_input is not None:
            return self.async_create_entry(
                title="Bluetooth LE Tracker", data={}, options=user_input
            )
        return self.async_show_form(step_id="user", data_schema=_scanner_schema())


class BluetoothLETrackerOptionsFlow(OptionsFlow):
    """Configure the scanner options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update scanner options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _scanner_schema(), self.config_entry.options
            ),
        )


class BluetoothLEDeviceFlow(ConfigSubentryFlow):
    """Configure an individual Bluetooth device."""

    def __init__(self) -> None:
        """Initialize the device flow."""
        self._address: str
        self._name: str

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Select a device or enter its address."""
        devices = {
            _normalize_address(info.address) or info.address: info.name
            for info in bluetooth.async_discovered_service_info(self.hass, False)
        }
        configured = {
            subentry.unique_id
            for subentry in self._get_entry().get_subentries_of_type(SUBENTRY_DEVICE)
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            if address := _normalize_address(user_input[CONF_ADDRESS]):
                if address in configured:
                    return self.async_abort(reason="already_configured")
                self._address = address
                self._name = (devices.get(address) or address).strip("\x00") or address
                return self._async_create_device()
            errors[CONF_ADDRESS] = "invalid_address"

        options = [
            SelectOptionDict(value=address, label=f"{name or address} ({address})")
            for address, name in sorted(devices.items())
            if address not in configured
        ]
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    @callback
    def _async_create_device(self) -> SubentryFlowResult:
        if any(
            subentry.unique_id == self._address
            for subentry in self._get_entry().get_subentries_of_type(SUBENTRY_DEVICE)
        ):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=self._name,
            unique_id=self._address,
            data={CONF_ADDRESS: self._address},
        )
