"""Repairs for the Mitsubishi Comfort integration."""

import asyncio
from ipaddress import IPv4Address
from typing import cast

from aiohttp import ClientSession
from mitsubishi_comfort import DeviceInfo, probe_candidate_ips
import probatio

from homeassistant.components.dhcp import async_discovered_service_info
from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.config_entries import OperationNotAllowed, UnknownEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_ADDRESSES, CONF_CREDENTIALS
from .coordinator import MitsubishiComfortConfigEntry
from .helpers import (
    async_disabled_serials,
    async_reconcile_missing_address_issue,
    has_full_credentials,
)


async def _async_reload_entry(
    hass: HomeAssistant, entry: MitsubishiComfortConfigEntry
) -> None:
    """Reload the entry, restoring the repair issue if the reload fails.

    The repairs framework deletes the issue when the fix flow finishes, and
    normally the reload's setup re-creates it while devices remain
    addressless — but a failed unload ends the reload before setup runs,
    which would leave the still-loaded entry without its fix flow.
    """
    try:
        if await hass.config_entries.async_reload(entry.entry_id):
            return
    except UnknownEntry:
        # Removed while this task was pending; nothing left to repair.
        return
    except OperationNotAllowed:
        # A FAILED_UNLOAD entry cannot reload; treat it as a failed reload so
        # a repeat repair attempt on the wedged entry keeps its issue.
        pass
    async_reconcile_missing_address_issue(hass, entry)


async def _async_probe(
    serial: str, cred: dict[str, str], address: str, session: ClientSession
) -> bool:
    """Return whether the device answers an authenticated probe at address."""
    info = DeviceInfo(
        serial=serial,
        label=serial,
        address="",
        mac=cred["mac"],
        unit_type="",
        password=cred["password"],
        crypto_serial=cred["crypto_serial"],
    )
    return bool(await probe_candidate_ips({serial: info}, [address], session=session))


class MissingAddressRepairFlow(RepairsFlow):
    """Collect LAN IPs for devices DHCP discovery has not resolved.

    The cloud never returns a device's LAN IP. DHCP discovery supplies it for
    devices Home Assistant can see, but not for devices on another subnet or
    VLAN — for those the user enters the IP here.
    """

    def __init__(self, entry: MitsubishiComfortConfigEntry) -> None:
        """Initialize the flow for the entry that raised the issue."""
        self.entry = entry
        super().__init__()

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the fix flow.

        The repairs manager passes the flow init data ({"issue_id": ...}) as
        user_input here, so redirect to a named step that sees real form
        input only.
        """
        return await self.async_step_addresses()

    async def async_step_addresses(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask for the LAN IP of each device that has none."""
        stored: dict[str, str] = dict(self.entry.data.get(CONF_ADDRESSES, {}))
        credentials: dict[str, dict[str, str]] = self.entry.data.get(
            CONF_CREDENTIALS, {}
        )
        # The freshly pruned credential cache reflects the account's current,
        # usable devices, so it decides which fields to offer — the registry
        # may be empty (no discovery succeeded yet) or hold removed devices.
        # Only fully-credentialed devices (secrets plus MAC): a partial record
        # cannot pass the authenticated probe, and setup counts its device as
        # incomplete rather than addressless. Disabled devices are skipped:
        # they may sit at another site and never be reachable from here.
        disabled = async_disabled_serials(self.hass, self.entry.entry_id)
        macs: dict[str, str] = {
            formatted: serial
            for serial, cred in credentials.items()
            if has_full_credentials(cred)
            and serial not in disabled
            and (formatted := dr.format_mac(cred["mac"])) not in stored
        }
        # The registry supplies friendly names; a device never registered
        # keeps its serial as the label.
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.entry.entry_id
        ):
            mac = next(
                (
                    conn_id
                    for conn_type, conn_id in device.connections
                    if conn_type == dr.CONNECTION_NETWORK_MAC
                ),
                None,
            )
            if mac is not None and (formatted := dr.format_mac(mac)) in macs:
                macs[formatted] = device.name_by_user or device.name or formatted

        errors: dict[str, str] = {}
        if user_input is not None:
            entered: dict[str, str] = {}
            for mac in macs:
                value = user_input.get(mac, "").strip()
                if not value:
                    continue
                try:
                    # IPv4 only: the local API URL is built without IPv6
                    # brackets, so an IPv6 literal can never work.
                    IPv4Address(value)
                except ValueError:
                    errors[mac] = "invalid_ip"
                else:
                    entered[mac] = value
            if not errors and entered:
                # Each address must answer an authenticated probe for its own
                # device: a stored wrong address would suppress this repair
                # while leaving the entry stuck in setup retries.
                by_mac = {
                    dr.format_mac(cred["mac"]): (serial, cred)
                    for serial, cred in credentials.items()
                    if has_full_credentials(cred)
                }
                session = async_get_clientsession(self.hass)
                reachable = await asyncio.gather(
                    *(
                        _async_probe(*by_mac[mac], address, session)
                        for mac, address in entered.items()
                    )
                )
                errors |= {
                    mac: "cannot_connect"
                    for mac, ok in zip(entered, reachable, strict=True)
                    if not ok
                }
            if not errors:
                # Re-read the cache: DHCP discovery may have stored addresses
                # while the probes above were awaited. On overlap the stored
                # lease wins — live discovery saw the device after the user
                # typed the address.
                current: dict[str, str] = self.entry.data.get(CONF_ADDRESSES, {})
                self.hass.config_entries.async_update_entry(
                    self.entry,
                    data={**self.entry.data, CONF_ADDRESSES: {**entered, **current}},
                )
                # The repairs framework deletes the issue after this step
                # returns; run the reload non-eagerly so it happens after that
                # deletion and setup can re-create the issue if devices are
                # still addressless.
                self.hass.async_create_task(
                    _async_reload_entry(self.hass, self.entry),
                    f"mitsubishi_comfort repair reload {self.entry.entry_id}",
                    eager_start=False,
                )
                return self.async_create_entry(data={})

        # Pre-fill with the submitted values on a validation error so the user
        # does not lose what they typed; otherwise suggest any IP the DHCP
        # sighting cache has picked up since setup.
        if user_input is None:
            user_input = {
                formatted: info.ip
                for info in async_discovered_service_info(self.hass)
                if (formatted := dr.format_mac(info.macaddress)) in macs
            }
        schema = probatio.Schema({probatio.Optional(mac): str for mac in macs})
        return self.async_show_form(
            step_id="addresses",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
            # The fields are keyed (and labeled) by raw MAC, so pair each name
            # with its MAC here or the user cannot tell which field is which.
            description_placeholders={
                "devices": ", ".join(f"{name} ({mac})" for mac, name in macs.items())
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create a fix flow for a missing-address issue."""
    if data is not None and (
        entry := hass.config_entries.async_get_entry(cast(str, data["entry_id"]))
    ):
        return MissingAddressRepairFlow(entry)
    return ConfirmRepairFlow()
