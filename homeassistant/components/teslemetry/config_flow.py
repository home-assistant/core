"""Config Flow for Teslemetry integration."""

import asyncio
from collections.abc import Mapping
import logging
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast, override

from aiohttp import ClientError
from bleak.exc import BleakError
from bleak_retry_connector import BleakNotFoundError, BleakOutOfConnectionSlotsError
import probatio
from tesla_fleet_api.const import (
    AuthorizedClientKeyType,
    AuthorizedClientState,
    AuthorizedClientType,
)
from tesla_fleet_api.exceptions import (
    BluetoothTimeout,
    BluetoothTransportError,
    EnergyGatewayUnreachable,
    InvalidToken,
    PrivateKeyError,
    SubscriptionRequired,
    TeslaFleetError,
    WhitelistOperationAttemptingToAddExistingKey,
    WhitelistOperationCouldNotStartLocalEntityAuth,
    WhitelistOperationLocalEntityAuthFailedCancelled,
    WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForTap,
    WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForUIAck,
    WhitelistOperationLocalEntityAuthFailedUIDenied,
    is_key_rejected,
)
from tesla_fleet_api.tesla import EnergySiteRouter
from tesla_fleet_api.tesla.powerwall import PowerwallAuthenticationError, PowerwallError
from tesla_fleet_api.tesla.vehicle.bluetooth import VehicleBluetooth
from tesla_fleet_api.teslemetry import Teslemetry
from tesla_fleet_api.teslemetry.energysite import AuthorizedClient, TeslemetryEnergySite

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.bluetooth import (
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_current_scanners,
    async_discovered_service_info,
    async_last_service_info,
    async_register_advertisement_callback,
    async_request_active_scan,
    async_scanner_count,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_ADDRESS, CONF_HOST, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowHandler, FlowResult
from homeassistant.helpers import config_entry_oauth2_flow, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import _BLE_KEY_ERRORS
from .const import (
    BLE_ADVERTISEMENT_TIMEOUT,
    CLIENT_ID,
    CONF_LEGACY_GATEWAY,
    CONF_SITE_ID,
    CONF_VIN,
    DOMAIN,
    GATEWAY_1_PART_NUMBER,
    ISSUE_TYPE_BLE_KEY_REJECTED,
    LOGGER,
    POWERWALL_KEY_FILE,
    SUBENTRY_TYPE_ENERGY_SITE,
    SUBENTRY_TYPE_VEHICLE,
    VEHICLE_KEY_FILE,
)
from .helpers import (
    PowerwallKeyRejectedError,
    async_get_ble_parent,
    async_get_local_networks,
    async_verify_local_gateway,
    cloud_energy_site,
)
from .models import TeslemetryConfigEntry, TeslemetryEnergyData


class PowerwallSetupError(Exception):
    """Signal a recoverable energy-site setup failure for the form to retry."""


class PowerwallLookupError(Exception):
    """Signal that the authorized-client lookup failed for a non-retryable reason."""


class VehicleSubentryFlowHandler(ConfigSubentryFlow):
    """Add local Bluetooth control to one of the account's vehicles."""

    def __init__(self) -> None:
        """Initialize the vehicle subentry flow."""
        self._vin: str | None = None
        self._title: str | None = None
        self._address: str | None = None
        self._vehicle: VehicleBluetooth | None = None
        self._pair_task: asyncio.Task[None] | None = None
        self._pair_error: dict[str, str] = {}
        self._key_added = False

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Select an account vehicle to add over Bluetooth, then pair it."""
        if not async_scanner_count(self.hass, connectable=True):
            return self.async_abort(reason="bluetooth_not_available")
        entry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        already_added = {
            subentry.data[CONF_VIN]
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_VEHICLE)
            if CONF_VIN in subentry.data
        }
        vehicle_metadata = entry.runtime_data.metadata_coordinator.data["vehicles"]
        choices = {
            vehicle.vin: vehicle.device.name or vehicle.vin
            for vehicle in entry.runtime_data.vehicles
            if vehicle.vin not in already_added
            # Vehicles without the command protocol (pre-2021 Model S/X) report
            # False and cannot be controlled over Bluetooth; None or a VIN not
            # yet in the metadata means unknown.
            and vehicle_metadata.get(vehicle.vin, {}).get("proxy") is not False
        }
        if not choices:
            if not entry.runtime_data.vehicles:
                return self.async_abort(reason="no_vehicles")
            if any(
                vehicle.vin not in already_added
                for vehicle in entry.runtime_data.vehicles
            ):
                return self.async_abort(reason="no_supported_vehicles")
            return self.async_abort(reason="all_vehicles_added")

        if user_input is not None:
            self._vin = user_input[CONF_VIN]
            self._title = choices[self._vin]
            return await self.async_step_scan()

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_VIN): probatio.In(choices)}
            ),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Re-run Bluetooth pairing for an already added vehicle."""
        if not async_scanner_count(self.hass, connectable=True):
            return self.async_abort(reason="bluetooth_not_available")
        self._vin = self._get_reconfigure_subentry().data[CONF_VIN]
        return await self.async_step_scan()

    async def async_step_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Find the vehicle over Bluetooth and connect to it."""
        if TYPE_CHECKING:
            assert self._vin is not None
        errors: dict[str, str] = {}
        placeholders = {"vin": self._vin}

        if user_input is not None:
            try:
                parent = await async_get_ble_parent(self.hass)
            except _BLE_KEY_ERRORS as err:
                LOGGER.debug("Bluetooth key load failed: %s", err)
                errors["base"] = "key_load_failed"
                placeholders["key_file"] = self.hass.config.path(VEHICLE_KEY_FILE)
            else:
                # The advertised BLE name is a hash of the VIN; match on its prefix.
                expected = parent.get_name(self._vin)[:17]
                if (info := self._async_find_vehicle(expected)) is None:
                    # The name is only in scan responses, so an active scan may be needed to see it.
                    await async_request_active_scan(self.hass)
                    if (info := self._async_find_vehicle(expected)) is None:
                        LOGGER.debug(
                            "No connectable advertisement matched Bluetooth name %s",
                            expected,
                        )
                    else:
                        # Ending the active scan drops the vehicle from a local adapter until its next advertisement.
                        heard: asyncio.Future[BluetoothServiceInfoBleak] = (
                            self.hass.loop.create_future()
                        )

                        @callback
                        def _async_heard(
                            service_info: BluetoothServiceInfoBleak,
                        ) -> None:
                            # An Auto scanner still in the scan's active window has yet to restart discovery.
                            if (
                                service_info.connectable
                                and not heard.done()
                                and not any(
                                    scanner.requested_mode is BluetoothScanningMode.AUTO
                                    and scanner.current_mode
                                    is BluetoothScanningMode.ACTIVE
                                    for scanner in async_current_scanners(self.hass)
                                )
                            ):
                                heard.set_result(service_info)

                        cancel = async_register_advertisement_callback(
                            self.hass, _async_heard, info.address
                        )
                        try:
                            async with asyncio.timeout(BLE_ADVERTISEMENT_TIMEOUT):
                                info = await heard
                        except TimeoutError:
                            LOGGER.debug(
                                "Vehicle not heard again after the active scan"
                            )
                        finally:
                            cancel()

                if info is None:
                    errors["base"] = "device_not_found"
                else:
                    self._address = info.address
                    # Uses default keepalive so the link survives the on-screen key-approval wait.
                    self._vehicle = parent.vehicles.createBluetooth(
                        self._vin, device=info.device
                    )
                    try:
                        await self._vehicle.connect()
                    except (BleakError, TeslaFleetError, TimeoutError) as err:
                        LOGGER.error("Failed to connect over Bluetooth: %s", err)
                        await self._async_disconnect()
                        cause = err.__cause__
                        last_info = async_last_service_info(
                            self.hass, info.address, connectable=True
                        )
                        if not isinstance(
                            cause, BleakNotFoundError | BleakOutOfConnectionSlotsError
                        ):
                            errors["base"] = "cannot_connect"
                        # bleak-retry-connector also raises BleakNotFoundError from a final connect timeout.
                        elif last_info is None or (
                            isinstance(cause, BleakNotFoundError)
                            and not isinstance(cause.__cause__, TimeoutError)
                        ):
                            errors["base"] = "device_not_found"
                        elif isinstance(cause, BleakOutOfConnectionSlotsError):
                            errors["base"] = "no_connection_slot"
                        # A timeout cannot tell a full vehicle from a weak signal.
                        else:
                            errors["base"] = "vehicle_unreachable"
                    else:
                        return await self.async_step_pair()

        return self.async_show_form(
            step_id="scan",
            errors=errors,
            description_placeholders=placeholders,
        )

    @callback
    def _async_find_vehicle(self, name_prefix: str) -> BluetoothServiceInfoBleak | None:
        """Return the discovered vehicle whose advertised name matches, if any."""
        return next(
            (
                info
                for info in async_discovered_service_info(self.hass, connectable=True)
                if info.name and info.name.startswith(name_prefix)
            ),
            None,
        )

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Check whether the virtual key is already whitelisted on the vehicle."""
        if TYPE_CHECKING:
            assert self._vehicle is not None
        try:
            await self._vehicle.handshakeVehicleSecurity()
        except (BleakError, TeslaFleetError, TimeoutError) as err:
            # Re-approval clears every fault is_key_rejected() reports.
            if is_key_rejected(err):
                return await self.async_step_instructions()
            LOGGER.error("Bluetooth security handshake failed: %s", err)
            # The scan step owns the form; re-show it so a retry redoes scan and connect.
            # pylint: disable-next=home-assistant-step_id-match-method
            return self.async_show_form(
                step_id="scan",
                # The key is already on the vehicle; say so rather than prompt a re-pair.
                errors={
                    "base": "key_unverified" if self._key_added else "cannot_connect"
                },
                description_placeholders={"vin": self._vin or ""},
            )
        finally:
            # Never hold the link while waiting on the user: a closed tab never removes the flow.
            await self._async_disconnect()
        if TYPE_CHECKING:
            assert self._address is not None
            assert self._vin is not None
        self._vehicle = None
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_entry()
            # The key was just verified, so a reconfigure with an unchanged address
            # schedules no reload to clear the repair.
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_TYPE_BLE_KEY_REJECTED}_{entry.entry_id}_{self._vin}",
            )
            return self.async_update_and_abort(
                entry,
                self._get_reconfigure_subentry(),
                data_updates={CONF_ADDRESS: self._address},
            )
        return self.async_create_entry(
            title=self._title or self._vin,
            data={CONF_VIN: self._vin, CONF_ADDRESS: self._address},
            unique_id=self._vin,
        )

    async def async_step_instructions(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask the user to approve the virtual key on the vehicle touchscreen."""
        if user_input is not None:
            return await self.async_step_authorize()
        errors = self._pair_error
        self._pair_error = {}
        return self.async_show_form(
            step_id="instructions",
            errors=errors,
            description_placeholders={"vin": self._vin or ""},
        )

    async def async_step_authorize(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add the virtual key to the vehicle while showing pairing progress."""
        if self._pair_task is None:
            # pair() can take minutes, so run it as a progress task rather than blocking the flow.
            self._pair_task = self.hass.async_create_task(self._async_pair())

        if not self._pair_task.done():
            return self.async_show_progress(
                step_id="authorize",
                progress_action="pair",
                progress_task=self._pair_task,
                description_placeholders={"vin": self._vin or ""},
            )

        task = self._pair_task
        self._pair_task = None
        try:
            task.result()
        except (BluetoothTransportError, BleakError) as err:
            LOGGER.debug("Bluetooth transport failed during pairing: %s", err)
            self._pair_error = {"base": "cannot_connect"}
            return self.async_show_progress_done(next_step_id="instructions")
        except (BluetoothTimeout, TimeoutError) as err:
            LOGGER.debug("Bluetooth pairing timed out: %s", err)
            self._pair_error = {"base": "timeout"}
            return self.async_show_progress_done(next_step_id="instructions")
        except WhitelistOperationAttemptingToAddExistingKey as err:
            LOGGER.debug("Virtual key is already on the whitelist: %s", err)
        except WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForTap as err:
            LOGGER.debug(
                "No key card was tapped before the vehicle stopped waiting: %s", err
            )
            self._pair_error = {"base": "tap_timeout"}
            return self.async_show_progress_done(next_step_id="instructions")
        except WhitelistOperationLocalEntityAuthFailedTimedOutWaitingForUIAck as err:
            LOGGER.debug("Key was not confirmed on the vehicle touchscreen: %s", err)
            self._pair_error = {"base": "confirm_timeout"}
            return self.async_show_progress_done(next_step_id="instructions")
        except (
            WhitelistOperationLocalEntityAuthFailedUIDenied,
            WhitelistOperationLocalEntityAuthFailedCancelled,
        ) as err:
            LOGGER.debug("Key was declined on the vehicle touchscreen: %s", err)
            self._pair_error = {"base": "pair_denied"}
            return self.async_show_progress_done(next_step_id="instructions")
        except WhitelistOperationCouldNotStartLocalEntityAuth as err:
            LOGGER.debug("Vehicle could not start the key card request: %s", err)
            self._pair_error = {"base": "auth_not_started"}
            return self.async_show_progress_done(next_step_id="instructions")
        except TeslaFleetError as err:
            LOGGER.error("Bluetooth pairing was rejected: %s", err)
            self._pair_error = {"base": "pair_failed"}
            return self.async_show_progress_done(next_step_id="instructions")
        self._key_added = True
        return self.async_show_progress_done(next_step_id="pair")

    async def _async_pair(self) -> None:
        """Add the key over a link that never outlives the attempt."""
        if TYPE_CHECKING:
            assert self._vehicle is not None
        try:
            # The library reconnects on demand, so each attempt starts from a new link.
            await self._vehicle.pair()
        finally:
            await self._async_disconnect()

    async def _async_disconnect(self) -> None:
        """Disconnect the BLE link, if any."""
        # Keep the reference: a step may still be awaiting this vehicle when the flow is removed.
        if self._vehicle is not None:
            try:
                await self._vehicle.disconnect()
            except (BleakError, TeslaFleetError, TimeoutError) as err:
                LOGGER.debug("Error disconnecting Bluetooth: %s", err)

    @callback
    @override
    def async_remove(self) -> None:
        """Release resources if the flow is abandoned mid-pairing."""
        # The pair task disconnects when it ends, so only disconnect here without one.
        if self._pair_task is not None:
            self._pair_task.cancel()
        elif self._vehicle is not None:
            self.hass.async_create_task(self._async_disconnect())


def _energy_site_name(energy_data: TeslemetryEnergyData) -> str | None:
    """Return the name of an energy site, if it has one."""
    name = energy_data.device.name
    return name if isinstance(name, str) else None


class EnergySitePairingFlow[_ResultT: FlowResult[Any, Any]](
    FlowHandler[Any, _ResultT, Any]
):
    """Local Powerwall pairing steps shared by the flows that add an energy site."""

    # The steps return the reusing flow's result type, which the checker cannot match.
    # pylint: disable=home-assistant-return-type

    def __init__(self) -> None:
        """Initialize the energy site pairing state."""
        super().__init__()
        self._energy_site: TeslemetryEnergySite | EnergySiteRouter | None = None
        self._key_pem: bytes | None = None
        self._public_key_der: bytes = b""
        self._public_key_b64: str = ""
        self._discovered_host: str = ""
        self._legacy_gateway: bool = False
        self._site_id: int | None = None
        self._site_name: str = ""
        self._approval_expired: bool = False

    async def _prepare_energy_site(self, energy_data: TeslemetryEnergyData) -> None:
        """Discover the gateway address and load the integration's RSA key.

        Raises PowerwallSetupError if the RSA key cannot be loaded.
        """
        energy_site = cast(TeslemetryEnergySite | EnergySiteRouter, energy_data.api)
        self._energy_site = energy_site
        site_info = energy_data.info_coordinator.data
        # Without listed gateways, fall back to the site id: the gateway DIN,
        # which starts with its part number.
        part_numbers = [
            gateway.get("part_number", "")
            for gateway in site_info.get("components_gateways", [])
        ] or [site_info.get("id", "")]
        self._legacy_gateway = any(
            part_number.startswith(GATEWAY_1_PART_NUMBER)
            for part_number in part_numbers
        )

        networks = await async_get_local_networks(self.hass)
        try:
            self._discovered_host = (
                await energy_site.find_gateway_address(networks) or ""
            )
        except (ClientError, TeslaFleetError, TimeoutError) as err:
            LOGGER.warning("Gateway address discovery failed: %s", err)
            self._discovered_host = ""
        else:
            if not self._discovered_host:
                LOGGER.warning("Gateway address discovery returned no address")

        path = self.hass.config.path(POWERWALL_KEY_FILE)
        keyholder = Teslemetry(
            session=async_get_clientsession(self.hass), access_token=""
        )
        try:
            await keyholder.get_rsa_private_key(path)
            self._key_pem = await self.hass.async_add_executor_job(
                Path(path).read_bytes
            )
        except (OSError, ValueError, PrivateKeyError) as err:
            LOGGER.debug("RSA key load failed: %s", err)
            raise PowerwallSetupError from err
        self._public_key_der = keyholder.rsa_public_der_pkcs1
        self._public_key_b64 = keyholder.rsa_public_der_pkcs1_b64

    async def _async_begin_pairing(self) -> _ResultT:
        """Resume or begin key pairing based on the key's state on the gateway."""
        try:
            client = await self._find_authorized_client()
        except PowerwallLookupError as err:
            raise PowerwallSetupError from err
        if client is not None:
            # Key already registered; do not re-register a pending one (it would reset).
            if client.state == AuthorizedClientState.VERIFIED:
                return await self.async_step_credentials()
            if client.state == AuthorizedClientState.PENDING_VERIFICATION:
                return await self.async_step_pair()
            if client.state != AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT:
                # Unrecognized state is unusable; treat it as a lookup failure.
                LOGGER.debug("Unrecognized authorized-client state: %s", client.state)
                raise PowerwallSetupError
            # Re-registering resets the expired window (no duplicate); fall through.

        if TYPE_CHECKING:
            assert self._energy_site is not None
        # Registration must reach Tesla, so it never routes to the local gateway.
        cloud_site = cloud_energy_site(self._energy_site)
        try:
            # Not revoked on removal: other consumers may share this key.
            LOGGER.info("Powerwall key setup: id=%s", cloud_site.energy_site_id)
            await cloud_site.add_authorized_client(
                self._public_key_der,
                description="Home Assistant",
                key_type=AuthorizedClientKeyType.RSA,
                authorized_client_type=AuthorizedClientType.CUSTOMER_MOBILE_APP,
            )
        except EnergyGatewayUnreachable:
            raise
        except (ClientError, TeslaFleetError) as err:
            LOGGER.error("Add authorized client failed: %s", err)
            raise PowerwallSetupError from err

        return await self.async_step_pair()

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> _ResultT:
        """Check once whether the pending key has been approved on the gateway."""
        if TYPE_CHECKING:
            assert self._energy_site is not None
        if user_input is None:
            return self.async_show_form(step_id="pair")

        if self._approval_expired:
            # The user saw the expired-window notice and submitted to try again.
            try:
                result = await self._async_begin_pairing()
            except EnergyGatewayUnreachable:
                return self.async_show_form(
                    step_id="pair", errors={"base": "powerwall_unreachable"}
                )
            except PowerwallSetupError:
                return self.async_show_form(
                    step_id="pair", errors={"base": "cannot_connect"}
                )
            self._approval_expired = False
            return result

        try:
            client = await self._find_authorized_client()
        except EnergyGatewayUnreachable:
            return self.async_show_form(
                step_id="pair", errors={"base": "powerwall_unreachable"}
            )
        except PowerwallLookupError:
            return self.async_show_form(
                step_id="pair", errors={"base": "cannot_connect"}
            )

        if client is None:
            return self.async_show_form(
                step_id="pair", errors={"base": "key_not_registered"}
            )
        if client.state == AuthorizedClientState.VERIFIED:
            return await self.async_step_credentials()
        if client.state == AuthorizedClientState.PENDING_VERIFICATION:
            return self.async_show_form(step_id="pair", errors={"base": "key_pending"})
        if client.state == AuthorizedClientState.PENDING_VERIFICATION_TIMEOUT:
            # Surface the expiry; the user's next submit reopens the window.
            self._approval_expired = True
            return self.async_show_form(step_id="pair", errors={"base": "key_expired"})
        # An unrecognized state reported as pending would trap the user forever.
        LOGGER.debug("Unrecognized authorized-client state: %s", client.state)
        return self.async_show_form(step_id="pair", errors={"base": "cannot_connect"})

    async def _find_authorized_client(self) -> AuthorizedClient | None:
        """Return our RSA key's authorized-client entry on the gateway, or None."""
        if TYPE_CHECKING:
            assert self._energy_site is not None
        try:
            result = await self._energy_site.find_authorized_clients()
        except EnergyGatewayUnreachable:
            # Unwrapped so callers can report an unreachable gateway as retryable.
            raise
        except (ClientError, TeslaFleetError) as err:
            # Raise so a failed lookup is not mistaken for an unregistered key.
            LOGGER.debug("find_authorized_clients failed: %s", err)
            raise PowerwallLookupError from err
        return next(
            (
                client
                for client in result.clients
                if client.public_key == self._public_key_b64
            ),
            None,
        )

    def _default_gateway_host(self) -> str:
        """Return the host to pre-fill on the credentials form, or "" for blank."""
        return self._discovered_host

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> _ResultT:
        """Collect the local gateway host/password and verify the LAN connection."""
        if self._legacy_gateway:
            return await self.async_step_legacy_credentials(user_input)
        return await self._async_step_gateway_credentials("credentials", user_input)

    async def async_step_legacy_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> _ResultT:
        """Collect the full Gateway 1 password and verify the LAN connection."""
        return await self._async_step_gateway_credentials(
            "legacy_credentials", user_input
        )

    async def _async_step_gateway_credentials(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> _ResultT:
        """Show the credentials form for step_id and verify what it submits."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if TYPE_CHECKING:
                assert self._energy_site is not None
                assert self._key_pem is not None
            host = user_input[CONF_HOST].strip()
            password = user_input[CONF_PASSWORD].strip()
            if not self._legacy_gateway:
                # The gateway accepts only the last 5 characters of the Wi-Fi password.
                password = password[-5:]
            try:
                await async_verify_local_gateway(
                    self.hass,
                    host,
                    password,
                    self._key_pem,
                    legacy_gateway=self._legacy_gateway,
                )
            except PowerwallKeyRejectedError as err:
                LOGGER.debug("Powerwall rejected the signed read: %s", err.__cause__)
                errors["base"] = "key_not_approved"
            except PowerwallAuthenticationError:
                errors["base"] = "invalid_password"
            except PowerwallError as err:
                LOGGER.debug("Local Powerwall verify failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return self._async_save_credentials(host, password)

        return self.async_show_form(
            step_id=step_id,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST,
                        default=self._default_gateway_host() or probatio.UNDEFINED,
                    ): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                }
            ),
            errors=errors,
        )

    @callback
    def _async_save_credentials(self, host: str, password: str) -> _ResultT:
        """Finish the flow with the verified gateway credentials."""
        raise NotImplementedError


class EnergySiteSubentryFlowHandler(
    EnergySitePairingFlow[SubentryFlowResult], ConfigSubentryFlow
):
    """Pair a local Powerwall gateway for TEDAPI v1r command routing."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Let the user opt an account energy site into local Powerwall control."""
        entry = cast(TeslemetryConfigEntry, self._get_entry())
        # runtime_data exists only while the entry is loaded; core clears it on unload.
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        added_site_ids = {
            subentry.unique_id
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_ENERGY_SITE
        }
        local_control_sites = [
            energy_data
            for energy_data in entry.runtime_data.energysites
            if energy_data.can_local_control
        ]
        available = {
            str(energy_data.id): energy_data
            for energy_data in local_control_sites
            if str(energy_data.id) not in added_site_ids
        }
        if not available:
            return self.async_abort(
                reason="all_sites_added" if local_control_sites else "no_powerwall"
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            energy_data = available[user_input[CONF_SITE_ID]]
            self._site_id = energy_data.id
            self._site_name = _energy_site_name(energy_data) or "Energy Site"
            try:
                await self._prepare_energy_site(energy_data)
                return await self._async_begin_pairing()
            except EnergyGatewayUnreachable:
                errors["base"] = "powerwall_unreachable"
            except PowerwallSetupError:
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SITE_ID): probatio.In(
                        {
                            site_id: _energy_site_name(energy_data) or site_id
                            for site_id, energy_data in available.items()
                        }
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Re-pair an added site's local Powerwall to update its credentials."""
        subentry = self._get_reconfigure_subentry()
        entry = cast(TeslemetryConfigEntry, self._get_entry())
        # runtime_data (the resolved energy sites) exists only while loaded.
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        energy_data = next(
            (
                energysite
                for energysite in entry.runtime_data.energysites
                if energysite.subentry_id == subentry.subentry_id
            ),
            None,
        )
        if energy_data is None:
            return self.async_abort(reason="cannot_connect")
        try:
            await self._prepare_energy_site(energy_data)
            return await self._async_begin_pairing()
        except EnergyGatewayUnreachable:
            return self.async_abort(reason="powerwall_unreachable")
        except PowerwallSetupError:
            return self.async_abort(reason="cannot_connect")

    @override
    def _default_gateway_host(self) -> str:
        """Return the host to pre-fill on the credentials form, or "" for blank.

        Discovery wins; on reconfigure a failed discovery falls back to the
        subentry's known host rather than leaving the field blank, so a
        password-only change is verified against the right gateway. A new
        site whose discovery failed is left blank.
        """
        if host := super()._default_gateway_host():
            return host
        if self.source == SOURCE_RECONFIGURE:
            return cast(str, self._get_reconfigure_subentry().data[CONF_HOST])
        return ""

    @callback
    @override
    def _async_save_credentials(self, host: str, password: str) -> SubentryFlowResult:
        """Persist the verified gateway credentials to the subentry."""
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_entry()
            subentry = self._get_reconfigure_subentry()
            self._async_update(
                entry,
                subentry,
                data_updates={
                    CONF_HOST: host,
                    CONF_PASSWORD: password,
                    CONF_LEGACY_GATEWAY: self._legacy_gateway,
                },
            )
            # Always reload, even when credentials are unchanged: an earlier
            # local-control initialization failure leaves only the cloud API active,
            # and successful re-verification must install the local-first router.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="reconfigure_successful")

        return self.async_create_entry(
            title=self._site_name,
            data={
                CONF_SITE_ID: self._site_id,
                CONF_HOST: host,
                CONF_PASSWORD: password,
                CONF_LEGACY_GATEWAY: self._legacy_gateway,
            },
            unique_id=str(self._site_id),
        )


class OAuth2FlowHandler(
    EnergySitePairingFlow[ConfigFlowResult],
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler,
    domain=DOMAIN,
):
    """Config flow to handle Teslemetry OAuth2 authentication."""

    DOMAIN = DOMAIN
    VERSION = 2

    def __init__(self) -> None:
        """Initialize config flow."""
        super().__init__()
        self.data: dict[str, Any] = {}
        self.uid: str | None = None
        self._entry: TeslemetryConfigEntry | None = None
        self._energy_data: TeslemetryEnergyData | None = None

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return LOGGER

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: TeslemetryConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types supported by this integration."""
        return {
            SUBENTRY_TYPE_VEHICLE: VehicleSubentryFlowHandler,
            SUBENTRY_TYPE_ENERGY_SITE: EnergySiteSubentryFlowHandler,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow start."""
        await async_import_client_credential(
            self.hass,
            DOMAIN,
            ClientCredential(CLIENT_ID, "", name="Teslemetry"),
        )
        return await super().async_step_user()

    @override
    async def async_oauth_create_entry(
        self,
        data: dict[str, Any],
    ) -> ConfigFlowResult:
        """Handle OAuth completion and create config entry."""
        self.data = data

        # Test the connection with the OAuth token
        errors = await self.async_test_connection(data)
        if errors:
            return self.async_abort(reason="oauth_error")

        await self.async_set_unique_id(self.uid)
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="reauth_account_mismatch")
            return self._async_apply_token(self._get_reauth_entry(), data)
        if self.source == SOURCE_RECONFIGURE:
            self._abort_if_unique_id_mismatch(reason="reconfigure_account_mismatch")
            return self._async_apply_token(self._get_reconfigure_entry(), data)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title="Teslemetry",
            data=data,
        )

    def _async_apply_token(
        self, entry: TeslemetryConfigEntry, data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Store the refreshed token and reload the entry exactly once."""
        if entry.state is not ConfigEntryState.LOADED:
            # Unloaded entries have no update listener, so no paired-reload warning.
            return self.async_update_reload_and_abort(entry, data=data)
        # Reload manually: async_update_reload_and_abort would warn (listener present).
        result = self.async_update_and_abort(entry, data=data)
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    async def async_test_connection(self, token_data: dict[str, Any]) -> dict[str, str]:
        """Test the connection with OAuth token."""
        access_token = token_data["token"]["access_token"]

        teslemetry = Teslemetry(
            session=async_get_clientsession(self.hass),
            access_token=access_token,
        )

        try:
            metadata = await teslemetry.metadata()
        except InvalidToken:
            return {"base": "invalid_access_token"}
        except SubscriptionRequired:
            return {"base": "subscription_required"}
        except ClientError:
            return {"base": "cannot_connect"}
        except TeslaFleetError as e:
            LOGGER.error("Teslemetry API error: %s", e)
            return {"base": "unknown"}

        self.uid = metadata["uid"]
        return {}

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauth on failure."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth dialog."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                description_placeholders={"name": "Teslemetry"},
            )

        return await super().async_step_user()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        return await self.async_step_user()

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Offer local control when a loaded account's own gateway is discovered."""
        await self.async_set_unique_id(format_mac(discovery_info.macaddress))
        self._abort_if_unique_id_configured()

        networks = await async_get_local_networks(self.hass)
        for entry in self.hass.config_entries.async_loaded_entries(DOMAIN):
            added_sites = {
                subentry.unique_id: subentry
                for subentry in entry.subentries.values()
                if subentry.subentry_type == SUBENTRY_TYPE_ENERGY_SITE
            }
            for energy_data in entry.runtime_data.energysites:
                if not energy_data.can_local_control:
                    continue
                subentry = added_sites.get(str(energy_data.id))
                if (
                    subentry is not None
                    and subentry.data[CONF_HOST] == discovery_info.ip
                ):
                    return self.async_abort(reason="already_configured")
                try:
                    host = await cloud_energy_site(
                        energy_data.api
                    ).find_gateway_address(networks)
                except (ClientError, TeslaFleetError, TimeoutError) as err:
                    LOGGER.debug(
                        "Gateway address lookup for site %s failed: %s",
                        energy_data.id,
                        err,
                    )
                    continue
                # Powerwall 3 hostnames do not carry the DIN, so match on the address.
                if host != discovery_info.ip:
                    continue
                if subentry is not None:
                    self.hass.config_entries.async_update_subentry(
                        entry, subentry, data={**subentry.data, CONF_HOST: host}
                    )
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                    return self.async_abort(reason="already_configured")
                self._entry = entry
                self._energy_data = energy_data
                self._site_id = energy_data.id
                self._site_name = _energy_site_name(energy_data) or "Energy Site"
                self.context["title_placeholders"] = {"name": self._site_name}
                return await self.async_step_dhcp_confirm()

        return self.async_abort(reason="no_matching_site")

    async def async_step_dhcp_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm local control of the discovered gateway, then pair it."""
        if TYPE_CHECKING:
            assert self._energy_data is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._prepare_energy_site(self._energy_data)
                return await self._async_begin_pairing()
            except EnergyGatewayUnreachable:
                errors["base"] = "powerwall_unreachable"
            except PowerwallSetupError:
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="dhcp_confirm",
            description_placeholders={"name": self._site_name},
            errors=errors,
        )

    @callback
    @override
    def _async_save_credentials(self, host: str, password: str) -> ConfigFlowResult:
        """Add the verified gateway to the account as an energy site subentry."""
        if TYPE_CHECKING:
            assert self._entry is not None
        if self.hass.config_entries.async_get_entry(self._entry.entry_id) is None:
            return self.async_abort(reason="account_removed")
        self.hass.config_entries.async_add_subentry(
            self._entry,
            ConfigSubentry(
                data=MappingProxyType(
                    {
                        CONF_SITE_ID: self._site_id,
                        CONF_HOST: host,
                        CONF_PASSWORD: password,
                        CONF_LEGACY_GATEWAY: self._legacy_gateway,
                    }
                ),
                subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
                title=self._site_name,
                unique_id=str(self._site_id),
            ),
        )
        return self.async_abort(reason="local_control_successful")
