"""Config flow for Bluetooth LE Tracker."""

import re
from typing import Any, override
from uuid import UUID

from bleak.uuids import normalize_uuid_str
import probatio

from homeassistant.components import bluetooth
from homeassistant.components.device_tracker import CONF_SCAN_INTERVAL, CONF_TRACK_NEW
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_ADDRESS, UnitOfTime
from homeassistant.core import callback
from homeassistant.data_entry_flow import Required
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    BATTERY_SERVICE_UUID,
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DEFAULT_BATTERY_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SUBENTRY_DEVICE,
)


def _scanner_schema() -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_TRACK_NEW, default=False): bool,
            probatio.Required(  # pylint: disable=home-assistant-config-flow-polling-field
                CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=3600,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement=UnitOfTime.SECONDS,
                )
            ),
        }
    )


def _battery_schema() -> dict:
    return {
        probatio.Required(CONF_TRACK_BATTERY, default=False): bool,
        Required(
            CONF_TRACK_BATTERY_INTERVAL,
            default=DEFAULT_BATTERY_INTERVAL_HOURS,
            visible={"field": CONF_TRACK_BATTERY, "value": True},
        ): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=8760,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement=UnitOfTime.HOURS,
            )
        ),
    }


def _normalize_address(address: str) -> str | None:
    address = address.strip()
    if re.fullmatch(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", address):
        return format_mac(address).upper()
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

    @callback
    def _async_advertises_battery(self, address: str) -> bool:
        """Check the device's last advertisement for the battery service."""
        info = bluetooth.async_last_service_info(self.hass, address, connectable=False)
        if info is None:
            return False
        advertised = (*info.service_uuids, *info.service_data)
        return any(
            normalize_uuid_str(uuid) == str(BATTERY_SERVICE_UUID) for uuid in advertised
        )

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
                if not self._async_advertises_battery(address):
                    return self._async_create_device({})
                return await self.async_step_battery()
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

    async def async_step_battery(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure battery tracking for the selected device."""
        if user_input is not None:
            return self._async_create_device(user_input)
        return self.async_show_form(
            step_id="battery", data_schema=probatio.Schema(_battery_schema())
        )

    @callback
    def _async_create_device(self, user_input: dict[str, Any]) -> SubentryFlowResult:
        if any(
            subentry.unique_id == self._address
            for subentry in self._get_entry().get_subentries_of_type(SUBENTRY_DEVICE)
        ):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=self._name,
            unique_id=self._address,
            data={
                CONF_ADDRESS: self._address,
                CONF_TRACK_BATTERY: user_input.get(CONF_TRACK_BATTERY, False),
                CONF_TRACK_BATTERY_INTERVAL: user_input.get(
                    CONF_TRACK_BATTERY_INTERVAL, DEFAULT_BATTERY_INTERVAL_HOURS
                ),
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Update the battery options of a device."""
        subentry = self._get_reconfigure_subentry()
        if not self._async_advertises_battery(subentry.data[CONF_ADDRESS]):
            return await self.async_step_reconfigure_unadvertised(user_input)
        return self._async_reconfigure_battery(user_input, "reconfigure")

    async def async_step_reconfigure_unadvertised(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Update battery options without a battery service advertisement."""
        return self._async_reconfigure_battery(user_input, "reconfigure_unadvertised")

    @callback
    def _async_reconfigure_battery(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                data_updates={
                    **user_input,
                    CONF_TRACK_BATTERY_INTERVAL: user_input.get(
                        CONF_TRACK_BATTERY_INTERVAL,
                        subentry.data[CONF_TRACK_BATTERY_INTERVAL],
                    ),
                },
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(_battery_schema()), subentry.data
            ),
        )
