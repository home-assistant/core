"""Base entity for Android TV Remote."""

from typing import Any, override

from androidtvremote2 import (
    AndroidTVRemote,
    CannotConnect,
    ConnectionClosed,
    InvalidAuth,
)

from homeassistant.const import CONF_MAC, CONF_NAME
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import (
    CONNECTION_BLUETOOTH,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.entity import Entity

from .const import CONF_APPS, CONF_WAKE_PORT, DOMAIN
from .helpers import AndroidTVRemoteConfigEntry


class AndroidTVRemoteBaseEntity(Entity):
    """Android TV Remote Base Entity."""

    _attr_name = None
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, api: AndroidTVRemote, config_entry: AndroidTVRemoteConfigEntry
    ) -> None:
        """Initialize the entity."""
        self._api = api
        self._config_entry = config_entry
        self._has_wake_port = CONF_WAKE_PORT in config_entry.data
        self._apps: dict[str, Any] = config_entry.options.get(CONF_APPS, {})
        self._attr_unique_id = config_entry.unique_id
        self._attr_is_on = (
            False if api.is_on is None and self._has_wake_port else api.is_on
        )
        device_info = api.device_info
        assert config_entry.unique_id
        self._attr_device_info = DeviceInfo(
            connections={
                (CONNECTION_BLUETOOTH, format_mac(config_entry.data[CONF_MAC]).upper())
            },
            identifiers={(DOMAIN, config_entry.unique_id)},
            name=config_entry.data[CONF_NAME],
        )
        if device_info:
            self._attr_device_info.manufacturer = device_info["manufacturer"]
            self._attr_device_info.model = device_info["model"]

    @callback
    def _is_available_updated(self, is_available: bool) -> None:
        """Update the state when the device is ready or unavailable."""
        if not is_available and self._has_wake_port:
            self._attr_available = True
            self._attr_is_on = False
        else:
            self._attr_available = is_available
        self.async_write_ha_state()

    @callback
    def _is_on_updated(self, is_on: bool) -> None:
        """Update the state when device turns on or off."""
        self._attr_is_on = is_on
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        self._api.add_is_available_updated_callback(self._is_available_updated)
        self._api.add_is_on_updated_callback(self._is_on_updated)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks."""
        self._api.remove_is_available_updated_callback(self._is_available_updated)
        self._api.remove_is_on_updated_callback(self._is_on_updated)

    async def _async_turn_on(self) -> None:
        """Turn the Android TV on, waking via the wake port if disconnected."""
        try:
            await self._api.async_turn_on()
        except InvalidAuth as exc:
            self._config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connection_closed"
            ) from exc
        except (CannotConnect, ConnectionClosed, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connection_closed"
            ) from exc

    def _send_key_command(self, key_code: str, direction: str = "SHORT") -> None:
        """Send a key press to Android TV.

        This does not block; it buffers the data and arranges
        for it to be sent out asynchronously.
        """
        try:
            self._api.send_key_command(key_code, direction)
        except ConnectionClosed as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connection_closed"
            ) from exc

    def _send_launch_app_command(self, app_link: str) -> None:
        """Launch an app on Android TV.

        This does not block; it buffers the data and arranges
        for it to be sent out asynchronously.
        """
        try:
            self._api.send_launch_app_command(app_link)
        except ConnectionClosed as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connection_closed"
            ) from exc
