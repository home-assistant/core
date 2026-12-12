"""UniFi Network services."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Self, override

import aiounifi
from aiounifi.models.api import ApiRequest
from aiounifi.models.client import ClientReconnectRequest, ClientRemoveRequest
import probatio

from homeassistant.const import CONF_HOST, CONF_PORT, CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN, LOGGER


class UnifiService(StrEnum):
    """Store keys for UniFi services."""

    CREATE_BACKUP = "create_backup"
    RECONNECT_CLIENT = "reconnect_client"
    REMOVE_CLIENTS = "remove_clients"


@dataclass
class ConsoleBackupRequest(ApiRequest):
    """Create a UniFi OS console backup in the console's local storage.

    The console backup includes the UniFi OS users and settings next to the
    applications, and is addressed on the console itself, not on the
    UniFi Network application behind /proxy/network.
    """

    @override
    def full_path(self, site: str, is_unifi_os: bool) -> str:
        """Create url to the console, outside of the UniFi Network proxy."""
        return f"/api{self.path}"

    @classmethod
    def create(cls) -> Self:
        """Create a console backup request."""
        return cls(method="post", path="/backup/now?destination=local")


@dataclass
class NetworkBackupRequest(ApiRequest):
    """Create a UniFi Network application backup."""

    @classmethod
    def create(cls) -> Self:
        """Create a backup request of settings only, without statistics."""
        return cls(
            method="post", path="/cmd/backup", data={"cmd": "backup", "days": -1}
        )


SERVICE_RECONNECT_CLIENT_SCHEMA = probatio.All(
    probatio.Schema({probatio.Required(CommonServiceArgument.DEVICE_ID): str})
)

SERVICE_TO_SCHEMA = {
    UnifiService.RECONNECT_CLIENT: SERVICE_RECONNECT_CLIENT_SCHEMA,
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for UniFi integration."""

    services = {
        UnifiService.CREATE_BACKUP: async_create_backup,
        UnifiService.RECONNECT_CLIENT: async_reconnect_client,
        UnifiService.REMOVE_CLIENTS: async_remove_clients,
    }

    async def async_call_unifi_service(service_call: ServiceCall) -> None:
        """Call correct UniFi service."""
        await services[UnifiService(service_call.service)](hass, service_call.data)

    for service in UnifiService:
        if service is UnifiService.CREATE_BACKUP:
            # The backup uses the integration's own credentials, so it must not
            # be callable by non-admin Home Assistant users.
            async_register_admin_service(
                hass, DOMAIN, service, async_call_unifi_service
            )
            continue
        hass.services.async_register(
            DOMAIN,
            service,
            async_call_unifi_service,
            schema=SERVICE_TO_SCHEMA.get(service),
        )


async def async_reconnect_client(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Try to get wireless client to reconnect to Wi-Fi."""
    device_registry = dr.async_get(hass)
    device_entry = device_registry.async_get(
        data[CommonServiceArgument.DEVICE_ID], include_child_devices=False
    )

    if device_entry is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="reconnect_client_device_not_found",
        )

    mac = ""
    for connection in device_entry.connections:
        if connection[0] == CONNECTION_NETWORK_MAC:
            mac = connection[1]
            break

    if mac == "":
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="reconnect_client_no_mac",
        )

    for config_entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if (
            (not (hub := config_entry.runtime_data).available)
            or (client := hub.api.clients.get(mac)) is None
            or client.is_wired
        ):
            continue

        try:
            await hub.api.request(ClientReconnectRequest.create(mac))
        except aiounifi.AiounifiException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reconnect_client_request_failed",
            ) from err


async def async_remove_clients(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Remove select clients from UniFi Network.

    Validates based on:
    - Total time between first seen and last seen is less than 15 minutes.
    - Neither IP, hostname nor name is configured.
    """
    for config_entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if not (hub := config_entry.runtime_data).available:
            continue

        clients_to_remove = []

        for client in hub.api.clients_all.values():
            if (
                client.last_seen
                and client.first_seen
                and client.last_seen - client.first_seen > 900
            ):
                continue

            if any({client.fixed_ip, client.hostname, client.name}):
                continue

            clients_to_remove.append(client.mac)

        if clients_to_remove:
            try:
                await hub.api.request(ClientRemoveRequest.create(clients_to_remove))
            except aiounifi.AiounifiException as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="remove_clients_request_failed",
                ) from err


async def async_create_backup(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Create a backup on every connected UniFi console or controller.

    A UniFi OS console gets a console backup, which includes its users. If that
    is not possible, or the controller is a stand-alone UniFi Network
    application, a UniFi Network backup is created instead.
    """
    failures: list[aiounifi.AiounifiException | TimeoutError] = []
    backed_up_consoles: set[tuple[str, int]] = set()
    for config_entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if not (hub := config_entry.runtime_data).available:
            continue

        if hub.api.connectivity.is_unifi_os:
            # The console backup is console wide, while entries are per site
            console = (config_entry.data[CONF_HOST], config_entry.data[CONF_PORT])
            if console in backed_up_consoles:
                continue
            try:
                await hub.api.request(ConsoleBackupRequest.create())
            except aiounifi.Forbidden:
                LOGGER.warning(
                    "UniFi OS console backup on %s was refused (403), the user "
                    "needs to be a Super Admin; creating a UniFi Network backup "
                    "instead, which does not include users",
                    config_entry.title,
                )
            except aiounifi.EndpointNotFound:
                LOGGER.info(
                    "UniFi OS console backup is not available on %s (404); "
                    "creating a UniFi Network backup instead",
                    config_entry.title,
                )
            except (aiounifi.AiounifiException, TimeoutError) as err:
                LOGGER.warning(
                    "UniFi OS console backup on %s failed (%s); creating a "
                    "UniFi Network backup instead",
                    config_entry.title,
                    err,
                )
            else:
                backed_up_consoles.add(console)
                continue

        try:
            await hub.api.request(NetworkBackupRequest.create())
        except (aiounifi.AiounifiException, TimeoutError) as err:
            failures.append(err)

    if failures:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="create_backup_request_failed",
        ) from failures[0]
