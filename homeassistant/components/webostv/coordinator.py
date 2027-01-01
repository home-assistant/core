"""Coordinator for the LG webOS TV integration."""

from datetime import datetime, timedelta
from typing import cast, override

from aiowebostv import (
    WebOsClient,
    WebOsTvConnectionError,
    WebOsTvPairError,
    WebOsTvState,
    WebOsTvWakeError,
)

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_BROADCAST_ADDRESS,
    CONF_CLIENT_SECRET,
    CONF_HOST,
    CONF_MAC,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    CoreState,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.trigger import PluggableAction
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)

from .const import CONF_WAKE_ON_LAN, DOMAIN, LOGGER
from .triggers.turn_on import async_get_turn_on_trigger

SCAN_INTERVAL = timedelta(seconds=10)

type WebOsTvConfigEntry = ConfigEntry[WebOsTvDataUpdateCoordinator]


class WebOsTvDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """Coordinator for the LG webOS TV integration."""

    config_entry: WebOsTvConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: WebOsTvConfigEntry,
        client: WebOsClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=config_entry.title,
            update_interval=SCAN_INTERVAL,
        )

        self.client = client
        self.turn_on = PluggableAction(self._async_turn_on_changed)
        self._cancel_wake_check: CALLBACK_TYPE | None = None
        self._turn_on_registered = False

    @callback
    def async_register_turn_on(self, device_id: str) -> CALLBACK_TYPE:
        """Monitor wake support while the media player is enabled."""
        unregister = self.turn_on.async_register(
            self.hass, async_get_turn_on_trigger(device_id)
        )
        self._turn_on_registered = True
        remove_listener = self.async_add_listener(self._async_update_wake_issues)
        remove_state_listener = self.config_entry.async_on_state_change(
            self._async_update_wake_issues
        )

        @callback
        def on_started(_hass: HomeAssistant) -> None:
            self._async_update_wake_issues()

        remove_start_listener = async_at_started(self.hass, on_started)

        @callback
        def remove() -> None:
            self._turn_on_registered = False
            remove_start_listener()
            remove_state_listener()
            remove_listener()
            unregister()
            self._async_cancel_wake_check()
            if self.config_entry.state is ConfigEntryState.LOADED:
                entry_id = self.config_entry.entry_id
                ir.async_delete_issue(self.hass, DOMAIN, f"missing_mac_{entry_id}")
                ir.async_delete_issue(self.hass, DOMAIN, f"wake_timeout_{entry_id}")

        return remove

    async def async_wake(self, context: Context | None) -> None:
        """Run the turn-on automation or wake the TV with Wake-on-LAN."""
        if self.turn_on:
            await self.turn_on.async_run(self.hass, context)
            return
        if not (macs := self.mac_addresses):
            return

        try:
            if broadcast_address := self.broadcast_address:
                await self.client.turn_on(macs, broadcast_address=broadcast_address)
            else:
                await self.client.turn_on(macs)
        except WebOsTvWakeError as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="wake_failed",
            ) from error

        if (
            self._turn_on_registered
            and self._cancel_wake_check is None
            and not self.turn_on
            and not (self.client.is_connected() and self.client.tv_state.is_on)
        ):
            self._cancel_wake_check = async_call_later(
                self.hass, 30, self._async_check_wake
            )

    @callback
    def _async_cancel_wake_check(self) -> None:
        """Cancel a pending wake check."""
        if self._cancel_wake_check:
            self._cancel_wake_check()
            self._cancel_wake_check = None

    @callback
    def _async_create_wake_issue(self, key: str) -> None:
        """Report a problem turning on this TV."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{key}_{self.config_entry.entry_id}",
            config_entry_id=self.config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={"device": self.config_entry.title},
        )

    @callback
    def _async_update_wake_issues(self) -> None:
        """Evaluate wake support after the turn-on trigger has been registered."""
        if (
            self.config_entry.state is not ConfigEntryState.LOADED
            or self.hass.state is not CoreState.running
        ):
            return

        entry_id = self.config_entry.entry_id
        connected = self.client.is_connected()
        if self.turn_on or self.mac_addresses:
            ir.async_delete_issue(self.hass, DOMAIN, f"missing_mac_{entry_id}")
        elif connected:
            self._async_create_wake_issue("missing_mac")

        if self.turn_on or (connected and self.client.tv_state.is_on):
            self._async_cancel_wake_check()
            ir.async_delete_issue(self.hass, DOMAIN, f"wake_timeout_{entry_id}")

    async def _async_check_wake(self, _now: datetime) -> None:
        """Check whether the TV woke up after sending the magic packet."""
        wake_check = self._cancel_wake_check
        await self.async_refresh()
        if wake_check is None or self._cancel_wake_check is not wake_check:
            return

        self._cancel_wake_check = None
        if (
            self.config_entry.state is ConfigEntryState.LOADED
            and self._turn_on_registered
            and not self.turn_on
            and not (self.client.is_connected() and self.client.tv_state.is_on)
        ):
            self._async_create_wake_issue("wake_timeout")

    @property
    def mac_addresses(self) -> list[str]:
        """Return the configured MAC address or persisted TV MAC addresses."""
        if mac := self.config_entry.options.get(CONF_WAKE_ON_LAN, {}).get(CONF_MAC):
            return [mac]
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, cast(str, self.config_entry.unique_id)), self.config_entry.entry_id
        )
        return [
            value
            for kind, value in (device.connections if device else ())
            if kind == dr.CONNECTION_NETWORK_MAC
        ]

    @property
    def broadcast_address(self) -> str | None:
        """Return the configured Wake-on-LAN destination."""
        return cast(
            str | None,
            self.config_entry.options.get(CONF_WAKE_ON_LAN, {}).get(
                CONF_BROADCAST_ADDRESS
            ),
        )

    @override
    async def _async_update_data(self) -> None:
        """Connect to LG webOS TV if not connected."""
        if self.client.is_connected():
            return

        try:
            await self.client.connect()
        except WebOsTvConnectionError as error:
            # can't recover if the TV is disconnected and no turn_on action,
            # automation triggers are attached only when Home Assistant is running
            if (
                not self.turn_on
                and not self.mac_addresses
                and self.config_entry.state is ConfigEntryState.LOADED
                and self.hass.state is CoreState.running
            ):
                raise UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="device_unreachable",
                ) from error
        except WebOsTvPairError as error:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
                translation_placeholders={"device": self.name},
            ) from error
        else:
            update_client_key(self.hass, self.config_entry, self.client)
            dr.async_get(self.hass).async_get_or_create_from_info(
                config_entry_id=self.config_entry.entry_id,
                device_info=self.device_info,
            )

    @property
    def device_info(self) -> dr.DeviceInfo:
        """Return the device info from the TV info received on connect."""
        tv_info = self.client.tv_info
        device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, cast(str, self.config_entry.unique_id))},
            manufacturer="LG",
            name=self.config_entry.title,
        )

        maj_v = tv_info.software.get("major_ver")
        min_v = tv_info.software.get("minor_ver")
        if maj_v and min_v:
            device_info.sw_version = f"{maj_v}.{min_v}"

        if model := tv_info.system.get("modelName"):
            device_info.model = model

        if serial_number := tv_info.system.get("serialNumber"):
            device_info.serial_number = serial_number

        if connections := {
            (dr.CONNECTION_NETWORK_MAC, mac)
            for mac in self.client.mac_addresses.values()
        }:
            device_info.connections = connections

        return device_info

    @callback
    def _async_turn_on_changed(self) -> None:
        """Handle turn_on action attached or removed."""
        if self.turn_on and not self.last_update_success:
            # recover availability without waiting for the next poll
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), "webostv turn_on refresh"
            )
        self.async_update_listeners()

    async def async_handle_update(self, tv_state: WebOsTvState) -> None:
        """Handle state update from TV."""
        self.async_update_listeners()


def update_client_key(
    hass: HomeAssistant, entry: WebOsTvConfigEntry, client: WebOsClient
) -> None:
    """Check and update stored client key if key has changed."""
    if client.client_key != entry.data[CONF_CLIENT_SECRET]:
        host = entry.data[CONF_HOST]
        LOGGER.debug("Updating client key for host %s", host)
        data = {CONF_HOST: host, CONF_CLIENT_SECRET: client.client_key}
        hass.config_entries.async_update_entry(entry, data=data)
