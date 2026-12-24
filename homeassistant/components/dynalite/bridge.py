"""Code to handle a Dynalite bridge."""

from collections.abc import Callable, Mapping
from typing import Any

from dynalite_devices_lib.dynalite_devices import (
    CONF_AREA as dyn_CONF_AREA,
    CONF_PRESET as dyn_CONF_PRESET,
    NOTIFICATION_PACKET,
    NOTIFICATION_PRESET,
    DynaliteBaseDevice,
    DynaliteDevices,
    DynaliteNotification,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    ATTR_AREA,
    ATTR_HOST,
    ATTR_PACKET,
    ATTR_PRESET,
    DEFAULT_PORT,
    DOMAIN,
    LOGGER,
    PLATFORMS,
)
from .convert_config import convert_config

type DynaliteConfigEntry = ConfigEntry[DynaliteBridge]


class DynaliteBridge:
    """Manages a single Dynalite bridge."""

    def __init__(self, hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
        """Initialize the bridge for a config entry."""
        config = convert_config(entry.data)
        self.hass = hass
        self.entry_id = entry.entry_id
        self.async_add_devices: dict[str, Callable] = {}
        self.waiting_devices: dict[str, list[DynaliteBaseDevice]] = {}
        self.host = config[CONF_HOST]
        self.port = config.get(CONF_PORT, DEFAULT_PORT)
        # Config saved when a device was removed; the next change to it reloads
        self.config_at_device_removal: Mapping[str, Any] | None = None
        # Platform and unique ID of what the config change being applied removes
        self._removed_devices: set[tuple[str, str]] = set()
        self._replaced_devices: set[tuple[str, str]] = set()
        # Configure the dynalite devices
        self.dynalite_devices = DynaliteDevices(
            new_device_func=self.add_devices_when_registered,
            update_device_func=self.update_device,
            notification_func=self.handle_notification,
            remove_device_func=self.remove_devices,
        )
        self.dynalite_devices.configure(config)

    async def async_setup(self) -> bool:
        """Set up a Dynalite bridge."""
        # Configure the dynalite devices
        LOGGER.debug("Setting up bridge - host %s", self.host)
        return await self.dynalite_devices.async_setup()

    async def async_reset(self) -> None:
        """Close the connection to the Dynalite gateway."""
        LOGGER.debug("Resetting bridge - host %s", self.host)
        await self.dynalite_devices.async_reset()

    @callback
    def reload_config(self, config: Mapping[str, Any]) -> None:
        """Reconfigure a bridge when config changes."""
        LOGGER.debug("Reloading bridge - host %s, config %s", self.host, config)
        self.dynalite_devices.configure(convert_config(config))
        removed, self._removed_devices = self._removed_devices, set()
        replaced, self._replaced_devices = self._replaced_devices, set()
        self._async_remove_entities(removed - replaced)
        if replaced:
            # The old entity has to be gone before the new one can be added
            self.hass.config_entries.async_schedule_reload(self.entry_id)

    @callback
    def remove_devices(self, devices: list[DynaliteBaseDevice]) -> None:
        """Note the devices that a new config removes or replaces."""
        self._removed_devices.update(
            (device.category, device.unique_id) for device in devices
        )

    @callback
    def _async_remove_entities(self, devices: set[tuple[str, str]]) -> None:
        """Remove the entities of devices that are no longer in the config.

        Home Assistant remembers what the user set on them, in case they return.
        """
        ent_reg = er.async_get(self.hass)
        for platform, unique_id in devices:
            if entity_id := ent_reg.async_get_entity_id(
                platform, DOMAIN, self.entity_unique_id(unique_id)
            ):
                LOGGER.debug("Removing %s, which is not configured", entity_id)
                ent_reg.async_remove(entity_id)

    def entity_unique_id(self, unique_id: str) -> str:
        """Return the entity's unique ID for a unique ID from the library.

        The library's ID is only unique within one Dynet network.
        """
        return f"{self.entry_id}_{unique_id.removeprefix(f'{DOMAIN}_')}"

    def update_signal(self, device: DynaliteBaseDevice | None = None) -> str:
        """Create signal to use to trigger entity update."""
        if device:
            signal = f"dynalite-update-{self.entry_id}-{device.unique_id}"
        else:
            signal = f"dynalite-update-{self.entry_id}"
        return signal

    @callback
    def update_device(self, device: DynaliteBaseDevice | None = None) -> None:
        """Call when a device or all devices should be updated."""
        if not device:
            # This is used to signal connection or
            # disconnection, so all devices may become
            # available or not.
            log_string = (
                "Connected" if self.dynalite_devices.connected else "Disconnected"
            )
            LOGGER.debug("%s to dynalite host", log_string)
            async_dispatcher_send(self.hass, self.update_signal())
        else:
            async_dispatcher_send(self.hass, self.update_signal(device))

    @callback
    def handle_notification(self, notification: DynaliteNotification) -> None:
        """Handle a notification from the platform and issue events."""
        if notification.notification == NOTIFICATION_PACKET:
            self.hass.bus.async_fire(
                "dynalite_packet",
                {
                    ATTR_HOST: self.host,
                    ATTR_PACKET: notification.data[NOTIFICATION_PACKET],
                },
            )
        if notification.notification == NOTIFICATION_PRESET:
            self.hass.bus.async_fire(
                "dynalite_preset",
                {
                    ATTR_HOST: self.host,
                    ATTR_AREA: notification.data[dyn_CONF_AREA],
                    ATTR_PRESET: notification.data[dyn_CONF_PRESET],
                },
            )

    @callback
    def register_add_devices(self, platform: str, async_add_devices: Callable) -> None:
        """Add an async_add_entities for a category."""
        self.async_add_devices[platform] = async_add_devices
        if platform in self.waiting_devices:
            self.async_add_devices[platform](self.waiting_devices[platform])

    def add_devices_when_registered(self, devices: list[DynaliteBaseDevice]) -> None:
        """Add the devices to HA if the add devices callback was registered.

        Otherwise queue until it is. The reload adds the ones that replace another.
        """
        self._replaced_devices.update(
            key
            for device in devices
            if (key := (device.category, device.unique_id)) in self._removed_devices
        )
        devices = [
            device
            for device in devices
            if (device.category, device.unique_id) not in self._replaced_devices
        ]
        for platform in PLATFORMS:
            platform_devices = [
                device for device in devices if device.category == platform
            ]
            if platform in self.async_add_devices:
                self.async_add_devices[platform](platform_devices)
            else:  # handle it later when it is registered
                if platform not in self.waiting_devices:
                    self.waiting_devices[platform] = []
                self.waiting_devices[platform].extend(platform_devices)
