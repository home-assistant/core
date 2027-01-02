"""Config flow for Victron Bluetooth Low Energy integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from victron_ble_control import (
    Charger,
    PairingError,
    VictronNotPaired,
    VictronSmartError,
)
from victron_ble_ha_parser import VictronBluetoothDeviceData

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_ADDRESS, CONF_PIN
from homeassistant.core import callback

from .const import CONF_ALLOW_CONTROL, DOMAIN, VICTRON_IDENTIFIER
from .coordinator import VictronBLEConfigEntry

_LOGGER = logging.getLogger(__name__)

STEP_ACCESS_TOKEN_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_ACCESS_TOKEN)): str,
    }
)

STEP_OPTIONS_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ALLOW_CONTROL, default=False): bool,
        probatio.Optional(probatio.Secret(CONF_PIN)): str,
    }
)


class VictronBLEConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Victron Bluetooth Low Energy."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: VictronBLEConfigEntry,
    ) -> VictronBLEOptionsFlow:
        """Return the options flow."""
        return VictronBLEOptionsFlow()

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_device: str | None = None
        self._discovered_devices: dict[str, str] = {}
        self._discovered_devices_info: dict[str, BluetoothServiceInfoBleak] = {}

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle the bluetooth discovery step."""
        _LOGGER.debug("async_step_bluetooth: %s", discovery_info.address)
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        device = VictronBluetoothDeviceData()
        if not device.supported(discovery_info):
            _LOGGER.debug("device %s not supported", discovery_info.address)
            return self.async_abort(reason="not_supported")

        self._discovered_device = discovery_info.address
        self._discovered_devices_info[discovery_info.address] = discovery_info
        self._discovered_devices[discovery_info.address] = discovery_info.name

        self.context["title_placeholders"] = {"name": discovery_info.name}

        return await self.async_step_access_token()

    async def async_step_access_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle advertisement key input."""
        # should only be called if there are discovered devices
        assert self._discovered_device is not None
        discovery_info = self._discovered_devices_info[self._discovered_device]
        title = discovery_info.name

        errors: dict[str, str] = {}
        if user_input is not None:
            # The key changes with the device PIN, so check the latest advertisement,
            # unless its mode is not recognized and the key can't be checked against it
            if (
                service_info := bluetooth.async_last_service_info(
                    self.hass, self._discovered_device, connectable=False
                )
            ) and VictronBluetoothDeviceData().supported(service_info):
                discovery_info = service_info
            # see if we can create a device with the access token
            device = VictronBluetoothDeviceData(user_input[CONF_ACCESS_TOKEN])
            if device.validate_advertisement_key(
                discovery_info.manufacturer_data[VICTRON_IDENTIFIER]
            ):
                return self.async_create_entry(
                    title=title,
                    data=user_input,
                )
            errors["base"] = "invalid_access_token"

        return self.async_show_form(
            step_id="access_token",
            data_schema=STEP_ACCESS_TOKEN_DATA_SCHEMA,
            description_placeholders={"title": title},
            errors=errors,
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle select a device to set up."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._discovered_device = address
            title = self._discovered_devices_info[address].name
            # pylint: disable-next=home-assistant-step_id-match-method
            return self.async_show_form(
                step_id="access_token",
                data_schema=STEP_ACCESS_TOKEN_DATA_SCHEMA,
                description_placeholders={"title": title},
            )

        await bluetooth.async_request_active_scan(self.hass)
        current_addresses = self._async_current_ids(include_ignore=False)
        for discovery_info in async_discovered_service_info(self.hass, False):
            address = discovery_info.address
            if address in current_addresses or address in self._discovered_devices:
                continue
            device = VictronBluetoothDeviceData()
            if device.supported(discovery_info):
                self._discovered_devices_info[address] = discovery_info
                self._discovered_devices[address] = discovery_info.name

        if len(self._discovered_devices) < 1:
            return self.async_abort(reason="no_devices_found")

        _LOGGER.debug("Discovered %s devices", len(self._discovered_devices))

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(self._discovered_devices)}
            ),
        )

    async def async_step_reauth(
        self, _entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a flow initialized by a reauth event."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reauth confirmation with a new encryption key."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            device = VictronBluetoothDeviceData(user_input[CONF_ACCESS_TOKEN])

            # Find the current advertisement data for this device
            for discovery_info in async_discovered_service_info(self.hass, False):
                if discovery_info.address == reauth_entry.unique_id:
                    mfr_data = discovery_info.manufacturer_data.get(VICTRON_IDENTIFIER)
                    if mfr_data is None or not device.validate_advertisement_key(
                        mfr_data
                    ):
                        errors["base"] = "invalid_access_token"
                        break
                    return self.async_update_reload_and_abort(
                        reauth_entry,
                        data_updates={CONF_ACCESS_TOKEN: user_input[CONF_ACCESS_TOKEN]},
                    )
            else:
                errors["base"] = "no_devices_found"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_ACCESS_TOKEN_DATA_SCHEMA,
            description_placeholders={"title": reauth_entry.title},
            errors=errors,
        )


class VictronBLEOptionsFlow(OptionsFlowWithReload):
    """Allow control, pairing with the charger if needed."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save the options once the connection is known to work."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = user_input.pop(CONF_PIN, "")
            if not user_input[CONF_ALLOW_CONTROL] or not (
                error := await self._async_connect(pin)
            ):
                return self.async_create_entry(data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                STEP_OPTIONS_DATA_SCHEMA, user_input or self.config_entry.options
            ),
            errors=errors,
        )

    async def _async_connect(self, pin: str) -> str | None:
        """Connect once, pairing first if there is a PIN. Return an error key."""
        if pin and not (len(pin) == 6 and pin.isascii() and pin.isdigit()):
            return "pin_format"
        entry: VictronBLEConfigEntry = self.config_entry
        address = entry.unique_id
        assert address is not None
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data.control:
            # Shares its lock, as the charger accepts one connection at a time
            charger = entry.runtime_data.control.charger
        else:
            charger = Charger(address, entry.title)
        try:
            await charger.connect(pin or None)
        except PairingError as err:
            if err.reason == "pairing_failed":
                # The only reason without an explanation of its own in the form
                _LOGGER.exception("Could not pair with %s", address)
            return err.reason
        except VictronNotPaired:
            return "not_paired"
        except VictronSmartError as err:
            _LOGGER.debug("Could not connect to %s: %s", address, err)
            return "cannot_connect"
        return None
