"""Config flow for the ESP-Weaver integration."""

import logging
from typing import Any, Final, override

from aioespweaver import (
    PROTOCOL_CLASSIC,
    DeviceConnectionError,
    DiscoveredDevice,
    ESPSecurityManager,
    async_discover_devices,
    node_name,
    read_node,
)
from aioespweaver.profiles import (
    GROUP_NEO,
    SOURCE_BUILTIN,
    ProductCandidate,
    devices_for,
    misfit,
    reported_model,
    scan_directory,
)
import esp_weaver_profiles
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers import selector

from .const import (
    CONF_CUSTOM_POP,
    CONF_IDENTITY_ADVERTISED,
    CONF_NODE_ID,
    CONF_SECURITY_VERSION,
    DOMAIN,
    PLATFORMS,
)
from .host import HomeAssistantHost
from .profiles import async_keep, options_with_binding

_LOGGER = logging.getLogger(__name__)

CONF_VENDOR: Final = "vendor"
CONF_PRODUCT: Final = "product"
CONF_DEVICE: Final = "device"

# What a device is called when nothing says what it is: firmware that
# advertises no model, and an entry whose node names nothing.
OTHER_DEVICE_LABEL: Final = "Other device"

POP_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(CONF_CUSTOM_POP): selector.TextSelector(
            selector.TextSelectorConfig(
                type=selector.TextSelectorType.PASSWORD,
                # Keeps the browser from offering the Home Assistant login.
                autocomplete="new-password",
            )
        ),
    }
)


def _dropdown(options: list[selector.SelectOptionDict]) -> selector.SelectSelector:
    """Return a dropdown of the given options."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


def _served(product: ProductCandidate) -> bool:
    """Say whether the product is one for the devices set up here.

    It is written for the RainMaker SDK whose devices are looked for, and
    every entity it declares is of a platform set up here.
    """
    return product.group != GROUP_NEO and product.platforms <= set(PLATFORMS)


class ESPWeaverConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a device: its vendor, its product, the device itself, its PoP."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with nothing chosen and no devices found."""
        self._products: dict[str, ProductCandidate] = {}
        self._vendor: str = ""
        self._product: ProductCandidate | None = None
        self._devices: list[DiscoveredDevice] = []
        self._device: DiscoveredDevice | None = None
        self._security = ESPSecurityManager()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whose product the device is."""
        if user_input is not None:
            self._vendor = user_input[CONF_VENDOR]
            return await self.async_step_product()

        products, _ = await self.hass.async_add_executor_job(
            scan_directory, esp_weaver_profiles.VENDORS_DIR, SOURCE_BUILTIN
        )
        self._products = {
            product.key: product
            for product in sorted(
                filter(_served, products),
                key=lambda p: (p.vendor, p.category_rank, p.product),
            )
        }
        language = self.hass.config.language
        vendors = {
            product.vendor: product.localized_vendor(language)
            for product in self._products.values()
        }
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_VENDOR): _dropdown(
                        [
                            selector.SelectOptionDict(label=label, value=vendor)
                            for vendor, label in sorted(vendors.items())
                        ]
                    )
                }
            ),
        )

    async def async_step_product(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which of the vendor's products the device is, then look for it."""
        if user_input is not None:
            self._product = self._products[user_input[CONF_PRODUCT]]
            return await self._async_discover()

        language = self.hass.config.language
        return self.async_show_form(
            step_id="product",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PRODUCT): _dropdown(
                        [
                            selector.SelectOptionDict(
                                label=product.localized_name(language), value=key
                            )
                            for key, product in self._products.items()
                            if product.vendor == self._vendor
                        ]
                    )
                }
            ),
        )

    async def _async_discover(self) -> ConfigFlowResult:
        """Look for devices on the local network that could be the product."""
        product = self._product
        assert product is not None

        # Devices of the RainMaker SDK set up here only, as the products
        # offered are (see _served): another SDK's device is spoken to
        # differently, whatever model it advertises.
        discovered = [
            device
            for device in await async_discover_devices(HomeAssistantHost(self.hass))
            if device.protocol is PROTOCOL_CLASSIC
        ]
        if not discovered:
            return self.async_abort(reason="no_devices_found")

        configured = self._async_current_ids()
        new = [device for device in discovered if device.node_id not in configured]
        if not new:
            return self.async_abort(reason="no_new_devices_found")

        # The devices that advertise themselves as the product first, then
        # those that advertise nothing. A device that advertises itself as
        # something else is not listed.
        self._devices = devices_for(product, new)
        if not self._devices:
            return self.async_abort(
                reason="no_fitting_devices",
                description_placeholders={
                    "product": product.localized_title(self.hass.config.language),
                    "found": str(len(new)),
                },
            )

        # Each is asked how it expects to be talked to; one that does not
        # answer is asked again when it is picked.
        await self._security.detect_all(self._devices)
        return await self.async_step_device()

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which of the devices found to add."""
        if user_input is not None:
            device = next(
                d for d in self._devices if d.node_id == user_input[CONF_DEVICE]
            )
            self._device = device
            await self.async_set_unique_id(device.node_id)
            self._abort_if_unique_id_configured()

            if device.security_version is None:
                # Did not answer during the scan; its HTTP server may have
                # still been starting.
                await self._security.detect(device)
            if device.security_version is None:
                return self.async_abort(
                    reason="security_unknown",
                    description_placeholders={"device": self._device_label(device)},
                )

            # Security 0 needs no proof of possession; 1 and 2 do.
            if device.security_version == 0:
                return await self._async_create_entry()
            return await self.async_step_pop()

        product = self._product
        assert product is not None
        silent = sum(not device.identity_advertised for device in self._devices)
        return self.async_show_form(
            step_id="device",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_DEVICE): _dropdown(
                        [
                            selector.SelectOptionDict(
                                label=self._device_label(device), value=device.node_id
                            )
                            for device in self._devices
                        ]
                    )
                }
            ),
            description_placeholders={
                "product": product.localized_title(self.hass.config.language),
                "matched": str(len(self._devices) - silent),
                "silent": str(silent),
                "other_device": OTHER_DEVICE_LABEL,
            },
        )

    def _device_label(self, device: DiscoveredDevice) -> str:
        """Return how the list names a device: ``Lightbulb-A10-1``.

        The product's label, the model the device advertised, and a number
        that tells the devices apart; neither the address nor the node id
        means anything to someone holding the device. A device that
        advertised nothing is ``Other device-1``.
        """
        advertised = device.identity_advertised
        kin = [d for d in self._devices if d.identity_advertised is advertised]
        position = kin.index(device) + 1
        if not advertised:
            return f"{OTHER_DEVICE_LABEL}-{position}"
        assert self._product is not None
        name = "-".join(part for part in (self._product.label, device.model) if part)
        return f"{name}-{position}"

    async def async_step_pop(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the proof of possession, and try it on the device."""
        device = self._device
        assert device is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            pop = user_input[CONF_CUSTOM_POP]
            try:
                accepted = await self._security.test_pop_connection(
                    device.ip, pop, device.port
                )
            except DeviceConnectionError:
                _LOGGER.debug("Could not try the PoP on %s", device.ip, exc_info=True)
                errors["base"] = "cannot_connect"
            else:
                if accepted:
                    device.pop = pop
                    return await self._async_create_entry()
                errors["base"] = "invalid_pop"

        return self.async_show_form(
            step_id="pop",
            data_schema=POP_SCHEMA,
            errors=errors,
            description_placeholders={"device": self._device_label(device)},
        )

    async def _async_create_entry(self) -> ConfigFlowResult:
        """Read the device, and create its entry bound to the chosen product."""
        device, product = self._device, self._product
        assert device is not None
        assert product is not None
        assert device.security_version is not None

        if (reported := await read_node(device)) is None or not reported[0]:
            return self.async_abort(reason="node_unread")
        config, params = reported

        # A device that advertised no model reports its firmware's project
        # name, which names no product, so its model is held against none.
        advertised = device.identity_advertised
        if advertised and misfit(product, reported_model(config)) is not None:
            return self.async_abort(
                reason="device_mismatch",
                description_placeholders={
                    "product": product.localized_title(self.hass.config.language),
                    "model": reported_model(config) or "-",
                },
            )

        data: dict[str, Any] = {
            CONF_HOST: device.ip,
            CONF_PORT: device.port,
            CONF_NODE_ID: device.node_id,
            CONF_SECURITY_VERSION: device.security_version,
            # Whether its mDNS record said what it is; older firmware's does not.
            CONF_IDENTITY_ADVERTISED: advertised,
        }
        if device.pop:
            data[CONF_CUSTOM_POP] = device.pop

        # The content is stored before the entry that is bound to it exists.
        binding = await async_keep(self.hass, product)
        return self.async_create_entry(
            title=node_name(config, params) or device.device_name or OTHER_DEVICE_LABEL,
            data=data,
            options=options_with_binding(None, binding),
        )
