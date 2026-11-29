"""Config flow for BLE Battery Management System integration."""

from dataclasses import dataclass
from typing import Any, Final, override

from aiobmsble.basebms import BaseBMS
from aiobmsble.utils import get_bms, identify
import probatio

from homeassistant import config_entries
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
    async_request_active_scan,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_ADVANCED_OPTIONS, CONF_KEEP_ALIVE, DOMAIN, LOGGER


@dataclass
class DiscoveredDevice:
    """A discovered Bluetooth device."""

    name: str
    discovery_info: BluetoothServiceInfoBleak
    type: str

    def model(self) -> str:
        """Return BMS type in capital letters, e.g. 'DUMMY BMS'."""
        return self.type.rsplit(".", 1)[1].replace("_", " ").upper()


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BT Battery Management System."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""

        self._disc_dev: DiscoveredDevice | None = None
        self._disc_devs: dict[str, DiscoveredDevice] = {}

    async def _async_device_supported(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> str | None:
        """Check if device is supported by an available BMS class."""
        if not (
            bms_classes := await identify(
                discovery_info.advertisement, discovery_info.address
            )
        ):
            return None
        bms_class = bms_classes[0]
        LOGGER.debug(
            "Device %s (%s) detected as '%s'",
            discovery_info.name,
            format_mac(discovery_info.address),
            bms_class.bms_descr(),
        )
        return str(bms_class.module())

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a flow initialized by Bluetooth discovery."""
        LOGGER.debug("Bluetooth device detected: %s", discovery_info)

        address: Final = discovery_info.address
        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured()

        if not (bms_module := await self._async_device_supported(discovery_info)):
            return self.async_abort(reason="not_supported")

        self._disc_dev = DiscoveredDevice(
            discovery_info.name, discovery_info, bms_module
        )
        self.context["title_placeholders"] = {
            "name": self._disc_dev.name,
            "id": address[-9:],  # remove OUI
            "model": self._disc_dev.model(),
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm bluetooth device discovery."""
        assert self._disc_dev is not None
        LOGGER.debug("confirm step for %s", self._disc_dev.name)

        if user_input is not None:
            return self.async_create_entry(
                title=self._disc_dev.name,
                data={"type": self._disc_dev.type},
            )

        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders=self.context.get("title_placeholders"),
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step to pick discovered device."""
        LOGGER.debug(
            "step user for %s",
            user_input[CONF_ADDRESS] if user_input else "selection",
        )

        if user_input is not None:
            address = str(user_input[CONF_ADDRESS])
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._disc_dev = self._disc_devs[address]

            return self.async_create_entry(
                title=self._disc_dev.name,
                data={"type": self._disc_dev.type},
            )

        await async_request_active_scan(self.hass)
        current_addresses: Final = self._async_current_ids(include_ignore=False)
        for discovery_info in list(
            async_discovered_service_info(self.hass, connectable=True)
        ):
            address = discovery_info.address
            if address in current_addresses or address in self._disc_devs:
                continue
            if not (bms_module := await self._async_device_supported(discovery_info)):
                continue

            self._disc_devs[address] = DiscoveredDevice(
                discovery_info.name, discovery_info, bms_module
            )

        if not self._disc_devs:
            return self.async_abort(reason="no_devices_found")

        devices: list[SelectOptionDict] = []
        for address, discovery in self._disc_devs.items():
            devices.append(
                SelectOptionDict(
                    value=address,
                    label=f"{discovery.name} ({address}) - {discovery.model()}",
                )
            )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(options=devices),
                    )
                }
            ),
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> OptionsFlowWithReload:
        """Create the options flow."""
        return OptionsFlowHandler(config_entry)


class OptionsFlowHandler(OptionsFlowWithReload):
    """Manage the options of the BMS class."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._bms_type: Final[str] = config_entry.data["type"]

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        bms_class: type[BaseBMS] | None = await get_bms(
            self._bms_type.rsplit(".", 1)[-1]
        )
        if not bms_class:
            return self.async_abort(reason="not_supported")

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Optional(CONF_PASSWORD): TextSelector(
                            TextSelectorConfig(
                                type=TextSelectorType.PASSWORD,
                                read_only=not bms_class.ACCEPT_SECRET,
                            )
                        ),
                        probatio.Optional(CONF_ADVANCED_OPTIONS): section(
                            probatio.Schema(
                                {
                                    probatio.Optional(
                                        CONF_KEEP_ALIVE, default=True
                                    ): BooleanSelector()
                                }
                            ),
                            {"collapsed": True},
                        ),
                    }
                ),
                self.config_entry.options,
            ),
        )
