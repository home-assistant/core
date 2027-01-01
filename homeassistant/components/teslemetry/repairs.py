"""Repairs for the Teslemetry integration."""

import asyncio
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientError
from bleak.exc import BleakError
import probatio
from tesla_fleet_api.exceptions import (
    BluetoothTimeout,
    BluetoothTransportError,
    PrivateKeyError,
    TeslaFleetError,
    TeslaFleetMessageFaultBusy,
    TeslaFleetMessageFaultInternal,
    TeslaFleetMessageFaultTimeout,
    is_key_rejected,
)
from tesla_fleet_api.router import VehicleRouter
from tesla_fleet_api.tesla.powerwall import PowerwallAuthenticationError, PowerwallError

from homeassistant.components.bluetooth import async_scanner_count
from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    FlowType,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from . import _async_get_rsa_key_pem
from .const import (
    BLE_DISCONNECT_TIMEOUT,
    CONF_LEGACY_GATEWAY,
    CONF_VIN,
    ISSUE_ENERGY_SITE_NOT_LOADED,
    ISSUE_ENERGY_SITE_NOT_PAIRED,
    ISSUE_GATEWAY_NOT_FOUND,
    ISSUE_TYPE_BLE_KEY_REJECTED,
    LOGGER,
    SUBENTRY_TYPE_VEHICLE,
    VEHICLE_ISSUE_LEARN_MORE,
)
from .helpers import (
    GatewayMismatchError,
    PowerwallKeyRejectedError,
    async_get_local_networks,
    async_verify_local_gateway,
    cloud_energy_site,
    is_unbridged_internal_gateway,
)
from .models import TeslemetryConfigEntry

BLE_HANDSHAKE_TIMEOUT = 60


class VehicleMetadataRepairFlow(RepairsFlow):
    """Handle a repair that clears once the vehicle metadata issue resolves."""

    def __init__(
        self, entry: TeslemetryConfigEntry, vin: str, issue_type: str, vehicle: str
    ) -> None:
        """Create flow."""
        self.entry = entry
        self.vin = vin
        self.issue_type = issue_type
        self.placeholders = {
            "vehicle": vehicle,
            "link": VEHICLE_ISSUE_LEARN_MORE.get(issue_type) or "",
        }

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            coordinator = self.entry.runtime_data.metadata_coordinator
            await coordinator.async_refresh()
            vehicles = (coordinator.data or {}).get("vehicles", {})
            still_present = vehicles.get(self.vin, {}).get("issue") == self.issue_type
            if coordinator.last_update_success and not still_present:
                return self.async_create_entry(data={})
            return self.async_show_form(
                step_id="confirm",
                description_placeholders=self.placeholders,
                errors={"base": "not_resolved"},
            )

        return self.async_show_form(
            step_id="confirm",
            description_placeholders=self.placeholders,
        )


class EnergySiteNotLoadedRepairFlow(ConfirmRepairFlow):
    """Reload the integration to read an energy site that setup left out."""

    def __init__(self, entry_id: str) -> None:
        """Create flow."""
        self._entry_id = entry_id

    @override
    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Reload on confirmation, which clears the issue once the site is read."""
        if user_input is None:
            return await super().async_step_confirm()
        await self.hass.config_entries.async_reload(self._entry_id)
        if issue := ir.async_get(self.hass).async_get_issue(
            self.handler, self.issue_id
        ):
            return self.async_show_form(
                step_id="confirm",
                description_placeholders=issue.translation_placeholders,
                errors={"base": "not_resolved"},
            )
        return self.async_create_entry(data={})


class BluetoothKeyRepairFlow(RepairsFlow):
    """Re-check a rejected Bluetooth key, then hand it to the vehicle's reconfigure flow."""

    def __init__(self, entry_id: str, subentry_id: str) -> None:
        """Create flow."""
        self._entry_id = entry_id
        self._subentry_id = subentry_id
        self._placeholders: dict[str, str] | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        if (
            issue := ir.async_get(self.hass).async_get_issue(
                self.handler, self.issue_id
            )
        ) is None:
            return self.async_abort(reason="issue_resolved")
        self._placeholders = issue.translation_placeholders
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Check the key with a Bluetooth security handshake and re-approve it if still rejected."""
        if user_input is None:
            return self._async_show_confirm_form()
        if ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id) is None:
            return self.async_abort(reason="issue_resolved")
        if not async_scanner_count(self.hass, connectable=True):
            return self.async_abort(reason="bluetooth_not_available")
        entry: TeslemetryConfigEntry | None = self.hass.config_entries.async_get_entry(
            self._entry_id
        )
        if (
            entry is None
            or entry.state is not ConfigEntryState.LOADED
            or (subentry := entry.subentries.get(self._subentry_id)) is None
        ):
            return self.async_abort(reason="bluetooth_not_loaded")
        # A reload while this flow is open can leave the vehicle without a Bluetooth router.
        router = next(
            (
                vehicle.api
                for vehicle in entry.runtime_data.vehicles
                if vehicle.vin == subentry.data[CONF_VIN]
                and isinstance(vehicle.api, VehicleRouter)
            ),
            None,
        )
        if router is None:
            return self.async_abort(reason="bluetooth_not_loaded")
        # The router's health check also refreshes the device handle the handshake connects with.
        if not await router.is_healthy():
            return self._async_show_confirm_form("cannot_connect")
        try:
            async with asyncio.timeout(BLE_HANDSHAKE_TIMEOUT):
                # Call the Bluetooth backend directly so no other backend can answer for it.
                # Vehicle security owns the key whitelist and answers while the vehicle sleeps.
                await router.primary.handshakeVehicleSecurity()
        except (
            TimeoutError,
            BluetoothTimeout,
            BluetoothTransportError,
            # Faults the vehicle asks the caller to retry.
            TeslaFleetMessageFaultBusy,
            TeslaFleetMessageFaultInternal,
            TeslaFleetMessageFaultTimeout,
        ) as err:
            LOGGER.debug("Bluetooth handshake could not reach the vehicle: %s", err)
            return self._async_show_confirm_form("cannot_connect")
        except TeslaFleetError as err:
            if not is_key_rejected(err):
                LOGGER.error("Bluetooth handshake failed: %s", err)
                return self._async_show_confirm_form("unknown")
        else:
            return self.async_create_entry(data={})
        # Only a rejected key reaches here. The reconfigure flow opens its own link
        # to the vehicle, so release this one first.
        try:
            async with asyncio.timeout(BLE_DISCONNECT_TIMEOUT):
                await router.primary.disconnect()
        except (BleakError, TeslaFleetError, TimeoutError) as err:
            LOGGER.warning("Error disconnecting Bluetooth before reconfigure: %s", err)
        result = await self.hass.config_entries.subentries.async_init(
            (self._entry_id, SUBENTRY_TYPE_VEHICLE),
            context={"source": SOURCE_RECONFIGURE, "subentry_id": self._subentry_id},
        )
        # Reconfigure aborts when the last Bluetooth scanner went away during the handshake.
        if result["type"] is FlowResultType.ABORT:
            return self.async_abort(reason=result["reason"])
        # Aborting keeps the issue open until the reconfigure reloads the entry.
        return self.async_abort(
            reason="reconfigure",
            next_flow=(FlowType.CONFIG_SUBENTRIES_FLOW, result["flow_id"]),
        )

    @callback
    def _async_show_confirm_form(self, error: str | None = None) -> RepairsFlowResult:
        """Show the confirm form with the issue's vehicle name."""
        return self.async_show_form(
            step_id="confirm",
            description_placeholders=self._placeholders,
            errors={"base": error} if error else None,
        )


class EnergySiteNotPairedRepairFlow(RepairsFlow):
    """Handle a repair that clears once Teslemetry is paired with the gateway."""

    def __init__(
        self, entry: TeslemetryConfigEntry, site_id: int, placeholders: dict[str, str]
    ) -> None:
        """Create flow."""
        self.entry = entry
        self.site_id = site_id
        self.placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            coordinator = self.entry.runtime_data.metadata_coordinator
            await coordinator.async_refresh()
            site = coordinator.data["energy_sites"].get(str(self.site_id), {})
            if coordinator.last_update_success and site.get("paired"):
                return self.async_create_entry(data={})
            return self.async_show_form(
                step_id="confirm",
                description_placeholders=self.placeholders,
                errors={"base": "not_resolved"},
            )

        return self.async_show_form(
            step_id="confirm",
            description_placeholders=self.placeholders,
        )


class GatewayNotFoundRepairFlow(RepairsFlow):
    """Handle a repair that finds a local Powerwall gateway's current address."""

    def __init__(
        self, entry_id: str, subentry_id: str, gateway_din: str | None
    ) -> None:
        """Create flow."""
        self.entry_id = entry_id
        self.subentry_id = subentry_id
        self._gateway_din = gateway_din
        self._entry: TeslemetryConfigEntry | None = None
        self._subentry: ConfigSubentry | None = None
        self._key_pem = b""
        self._default_host = ""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Look up the gateway's address through the cloud before asking the user."""
        entry: TeslemetryConfigEntry | None = self.hass.config_entries.async_get_entry(
            self.entry_id
        )
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        energy_data = next(
            (
                energysite
                for energysite in entry.runtime_data.energysites
                if energysite.subentry_id == self.subentry_id
            ),
            None,
        )
        if energy_data is None or self.subentry_id not in entry.subentries:
            return self.async_abort(reason="entry_not_loaded")
        self._entry = entry
        self._subentry = entry.subentries[self.subentry_id]

        try:
            self._key_pem = await _async_get_rsa_key_pem(self.hass)
        except (OSError, ValueError, PrivateKeyError) as err:
            LOGGER.debug("RSA key load failed: %s", err)
            return self.async_abort(reason="cannot_connect")

        networks = await async_get_local_networks(self.hass)
        try:
            host = await cloud_energy_site(energy_data.api).find_gateway_address(
                networks
            )
        except (ClientError, TeslaFleetError, TimeoutError) as err:
            LOGGER.debug("Gateway address lookup failed: %s", err)
            lookup_failed = True
            host = None
        else:
            lookup_failed = False
        errors: dict[str, str] = {}
        if host:
            if (error := await self._async_verify(host)) is None:
                return self._async_save_host(host)
            errors["base"] = error

        if lookup_failed:
            self._default_host = self._subentry.data[CONF_HOST]
            return self._async_show_host_form("host", errors)
        if host is None:
            self._default_host = ""
            return self._async_show_host_form("host_off_network", errors)
        self._default_host = host
        if is_unbridged_internal_gateway(host, networks):
            return self._async_show_host_form("host_internal", errors)
        return self._async_show_host_form("host", errors)

    async def async_step_host(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the gateway's address and verify it with the saved password."""
        return await self._async_handle_host_step("host", user_input)

    async def async_step_host_internal(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the gateway's address when only an internal address was reported."""
        return await self._async_handle_host_step("host_internal", user_input)

    async def async_step_host_off_network(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the gateway's address when no network address was reported."""
        return await self._async_handle_host_step("host_off_network", user_input)

    async def _async_handle_host_step(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> RepairsFlowResult:
        """Verify a submitted gateway address or re-show the host form."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if (error := await self._async_verify(host)) is None:
                return self._async_save_host(host)
            errors["base"] = error
            self._default_host = host
        return self._async_show_host_form(step_id, errors)

    @callback
    def _async_show_host_form(
        self, step_id: str, errors: dict[str, str]
    ) -> RepairsFlowResult:
        """Show the gateway address form."""
        if TYPE_CHECKING:
            assert self._subentry is not None
        return self.async_show_form(
            step_id=step_id,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST, default=self._default_host or probatio.UNDEFINED
                    ): str
                }
            ),
            description_placeholders={"site": self._subentry.title},
            errors=errors,
        )

    async def _async_verify(self, host: str) -> str | None:
        """Verify the gateway at host, returning an error key on failure."""
        if TYPE_CHECKING:
            assert self._subentry is not None
        try:
            await async_verify_local_gateway(
                self.hass,
                host,
                self._subentry.data[CONF_PASSWORD],
                self._key_pem,
                legacy_gateway=self._subentry.data.get(CONF_LEGACY_GATEWAY, False),
                gateway_din=self._gateway_din,
            )
        except GatewayMismatchError:
            return "wrong_gateway"
        except PowerwallKeyRejectedError as err:
            LOGGER.warning("Powerwall rejected the signed read: %s", err.__cause__)
            return "key_not_approved"
        except PowerwallAuthenticationError as err:
            LOGGER.warning("Powerwall at %s rejected the password: %s", host, err)
            return "invalid_auth"
        except PowerwallError as err:
            LOGGER.warning("Local Powerwall verify failed at %s: %s", host, err)
            return "cannot_connect"
        return None

    @callback
    def _async_save_host(self, host: str) -> RepairsFlowResult:
        """Persist the verified gateway address and reload to restore local control."""
        if TYPE_CHECKING:
            assert self._entry is not None
            assert self._subentry is not None
        self.hass.config_entries.async_update_subentry(
            self._entry, self._subentry, data={**self._subentry.data, CONF_HOST: host}
        )
        self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow."""
    if (
        data is not None
        and data.get("issue_type") == ISSUE_TYPE_BLE_KEY_REJECTED
        and isinstance(entry_id := data.get("entry_id"), str)
        and isinstance(subentry_id := data.get("subentry_id"), str)
    ):
        return BluetoothKeyRepairFlow(entry_id, subentry_id)
    if (
        data is not None
        and isinstance(entry_id := data.get("entry_id"), str)
        and isinstance(vin := data.get("vin"), str)
        and isinstance(issue_type := data.get("issue_type"), str)
        and isinstance(vehicle := data.get("vehicle"), str)
        and (entry := hass.config_entries.async_get_entry(entry_id)) is not None
        and entry.state is ConfigEntryState.LOADED
    ):
        return VehicleMetadataRepairFlow(entry, vin, issue_type, vehicle)
    if (
        issue_id.startswith(f"{ISSUE_ENERGY_SITE_NOT_LOADED}_")
        and data is not None
        and isinstance(entry_id := data.get("entry_id"), str)
    ):
        return EnergySiteNotLoadedRepairFlow(entry_id)
    if (
        issue_id.startswith(f"{ISSUE_ENERGY_SITE_NOT_PAIRED}_")
        and data is not None
        and isinstance(entry_id := data.get("entry_id"), str)
        and isinstance(site_id := data.get("site_id"), int)
        and isinstance(site := data.get("site"), str)
        and isinstance(link := data.get("link"), str)
        and (entry := hass.config_entries.async_get_entry(entry_id)) is not None
        and entry.state is ConfigEntryState.LOADED
    ):
        return EnergySiteNotPairedRepairFlow(
            entry, site_id, {"site": site, "link": link}
        )
    if (
        issue_id.startswith(f"{ISSUE_GATEWAY_NOT_FOUND}_")
        and data is not None
        and isinstance(entry_id := data.get("entry_id"), str)
        and isinstance(subentry_id := data.get("subentry_id"), str)
    ):
        gateway_din = data.get("gateway_din")
        return GatewayNotFoundRepairFlow(
            entry_id, subentry_id, gateway_din if isinstance(gateway_din, str) else None
        )

    return ConfirmRepairFlow()
