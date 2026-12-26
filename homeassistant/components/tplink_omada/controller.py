"""Controller for sharing Omada API coordinators between platforms."""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from propcache.api import cached_property
from tplink_omada_client import OmadaClient, OmadaSiteClient
from tplink_omada_client.devices import OmadaListDevice, OmadaSwitch

from homeassistant.core import HomeAssistant, callback

from .coordinator import (
    OmadaClientsCoordinator,
    OmadaControllerStatusCoordinator,
    OmadaControllerUpdateCoordinator,
    OmadaDevicesCoordinator,
    OmadaGatewayCoordinator,
    OmadaKnownClientsCoordinator,
    OmadaSwitchPortCoordinator,
    OmadaVpnPoliciesCoordinator,
)

if TYPE_CHECKING:
    from asyncio import Task

    from . import OmadaConfigEntry


class OmadaSiteController:
    """Controller for the Omada SDN site."""

    device_tracker_setup_task: Task[None] | None = None
    device_trackers_loaded = False

    _gateway_coordinator: OmadaGatewayCoordinator | None = None
    _vpn_policies_coordinator: OmadaVpnPoliciesCoordinator | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OmadaConfigEntry,
        controller_client: OmadaClient,
        omada_client: OmadaSiteClient,
    ) -> None:
        """Create the controller."""
        self._hass = hass
        self._config_entry = config_entry
        self._controller_client = controller_client
        self._omada_client = omada_client

        self._controller_status_coordinator = OmadaControllerStatusCoordinator(
            hass, config_entry, controller_client
        )
        self._controller_update_coordinator = OmadaControllerUpdateCoordinator(
            hass, config_entry, controller_client
        )
        self._switch_port_coordinators: dict[str, OmadaSwitchPortCoordinator] = {}
        self._devices_coordinator = OmadaDevicesCoordinator(
            hass, config_entry, omada_client
        )

    async def initialize_first_refresh(self) -> None:
        """Initialize equipment coordinators and perform the first refresh."""
        await self._controller_status_coordinator.async_config_entry_first_refresh()
        await self._controller_update_coordinator.async_request_refresh()
        await self._devices_coordinator.async_config_entry_first_refresh()

        devices = self._devices_coordinator.data.values()
        gateway = next((d for d in devices if d.type == "gateway"), None)
        if gateway:
            self._gateway_coordinator = OmadaGatewayCoordinator(
                self._hass, self._config_entry, self._omada_client, gateway.mac
            )
            await self._gateway_coordinator.async_config_entry_first_refresh()
            self._vpn_policies_coordinator = OmadaVpnPoliciesCoordinator(
                self._hass, self._config_entry, self._omada_client
            )
            await self._vpn_policies_coordinator.async_config_entry_first_refresh()

    async def async_refresh_clients(self) -> bool:
        """Fetch the client data the trackers need and return if it is available."""
        known_clients_coordinator = self.known_clients_coordinator
        if known_clients_coordinator.data_or_none is None:
            await known_clients_coordinator.async_refresh()
            if not known_clients_coordinator.last_update_success:
                return False
            # Keep the client history on its normal refresh interval, so that
            # retries only query the connected clients.
            self._config_entry.async_on_unload(
                known_clients_coordinator.async_add_listener(lambda: None)
            )

        await self.clients_coordinator.async_refresh()
        return self.clients_coordinator.last_update_success

    async def async_register_device_entities(
        self,
        device_filter: Callable[[OmadaListDevice], bool],
        entity_callback: Callable[[OmadaListDevice], Awaitable[None]],
    ) -> None:
        """Register entities for devices matching the given filter.

        Allows us to handle newly commissioned devices, and devices that aren't
        currently in a queryable state.

        Args:
            device_filter: Function that returns True if a device should be processed.
            entity_callback: Given a discovered Omada device, creates entities for that device.
        """
        # Track which devices have been processed already
        processed_devices: set[str] = set()

        async def _async_register_entities() -> None:
            """Register entities for devices that match the filter."""
            devices_to_process = [
                device
                for device in self._devices_coordinator.data.values()
                if device_filter(device) and device.mac not in processed_devices
            ]

            if not devices_to_process:
                return

            for device in devices_to_process:
                processed_devices.add(device.mac)
                await entity_callback(device)

        @callback
        def _handle_devices_update() -> None:
            self._config_entry.async_create_task(self._hass, _async_register_entities())

        self._config_entry.async_on_unload(
            self._devices_coordinator.async_add_listener(_handle_devices_update)
        )

        # Call once on initial setup
        await _async_register_entities()

    @property
    def controller_client(self) -> OmadaClient:
        """Get the connected client API for the Omada Controller."""
        return self._controller_client

    @property
    def omada_client(self) -> OmadaSiteClient:
        """Get the connected client API for the site to manage."""
        return self._omada_client

    def get_switch_port_coordinator(
        self, switch: OmadaSwitch
    ) -> OmadaSwitchPortCoordinator:
        """Get coordinator for network port information of a given switch."""
        if switch.mac not in self._switch_port_coordinators:
            self._switch_port_coordinators[switch.mac] = OmadaSwitchPortCoordinator(
                self._hass, self._config_entry, self._omada_client, switch
            )

        return self._switch_port_coordinators[switch.mac]

    @property
    def controller_status_coordinator(self) -> OmadaControllerStatusCoordinator:
        """Get the coordinator for the Omada Controller status."""
        return self._controller_status_coordinator

    @property
    def controller_update_coordinator(self) -> OmadaControllerUpdateCoordinator:
        """Get the coordinator for Omada Controller firmware updates."""
        return self._controller_update_coordinator

    @property
    def gateway_coordinator(self) -> OmadaGatewayCoordinator | None:
        """Gets the coordinator for site's gateway, or None if there is no gateway."""
        return self._gateway_coordinator

    @property
    def devices_coordinator(self) -> OmadaDevicesCoordinator:
        """Gets the coordinator for site's devices."""
        return self._devices_coordinator

    @cached_property
    def clients_coordinator(self) -> OmadaClientsCoordinator:
        """Gets the coordinator for site's clients."""
        return OmadaClientsCoordinator(
            self._hass, self._config_entry, self._omada_client
        )

    @cached_property
    def known_clients_coordinator(self) -> OmadaKnownClientsCoordinator:
        """Gets the coordinator for all clients known to the controller."""
        return OmadaKnownClientsCoordinator(
            self._hass, self._config_entry, self._omada_client
        )

    @property
    def vpn_policies_coordinator(self) -> OmadaVpnPoliciesCoordinator | None:
        """Gets the coordinator for site's VPN policies, or None if there is no gateway."""
        return self._vpn_policies_coordinator
