"""Coordinator for the WeatherFlow integration."""

from pyweatherflowudp.client import EVENT_DEVICE_DISCOVERED, WeatherFlowListener
from pyweatherflowudp.device import EVENT_LOAD_COMPLETE, WeatherFlowDevice
from pyweatherflowudp.errors import ListenerError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.start import async_at_started

from .const import DOMAIN, LOGGER

type WeatherFlowConfigEntry = ConfigEntry[WeatherFlowCoordinator]


class WeatherFlowCoordinator:
    """Manage the WeatherFlow UDP listener and discovered devices."""

    def __init__(
        self, hass: HomeAssistant, config_entry: WeatherFlowConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        self.hass = hass
        self.config_entry = config_entry
        self.client = WeatherFlowListener()
        self.signal_device_add = f"{DOMAIN}_{config_entry.entry_id}_add"

    @property
    def devices(self) -> list[WeatherFlowDevice]:
        """Return discovered WeatherFlow devices."""
        return self.client.devices

    async def async_start(self) -> None:
        """Start listening for WeatherFlow UDP broadcasts."""
        self.config_entry.async_on_unload(
            self.client.on(EVENT_DEVICE_DISCOVERED, self._async_device_discovered)
        )
        try:
            await self.client.start_listening()
        except ListenerError as ex:
            raise ConfigEntryNotReady from ex

    async def async_stop(self) -> None:
        """Stop listening for WeatherFlow UDP broadcasts."""
        await self.client.stop_listening()

    @callback
    def _async_device_discovered(self, device: WeatherFlowDevice) -> None:
        """Handle a newly discovered WeatherFlow device."""
        LOGGER.debug("Found a device: %s", device)

        @callback
        def _async_add_device_if_started(_: object) -> None:
            async_at_started(
                self.hass,
                callback(
                    lambda _: async_dispatcher_send(
                        self.hass, self.signal_device_add, device
                    )
                ),
            )

        self.config_entry.async_on_unload(
            device.on(EVENT_LOAD_COMPLETE, _async_add_device_if_started)
        )
