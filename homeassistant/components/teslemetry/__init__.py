"""Teslemetry integration."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial
import logging
from pathlib import Path
import re
from typing import Any, Final, cast

from aiohttp import ClientError
from bleak.exc import BleakError
from tesla_fleet_api.const import Scope
from tesla_fleet_api.exceptions import (
    Forbidden,
    InvalidToken,
    LoginRequired,
    PrivateKeyError,
    SubscriptionRequired,
    TeslaFleetError,
    is_key_rejected,
)
from tesla_fleet_api.router import VehicleRouter, is_failover_safe
from tesla_fleet_api.tesla import EnergySiteRouter
from tesla_fleet_api.tesla.powerwall import (
    PowerwallClient,
    PowerwallConnectionError,
    PowerwallEnergySite,
    PowerwallError,
    PowerwallRateLimitError,
)
from tesla_fleet_api.tesla.vehicle.bluetooth import VehicleBluetooth
from tesla_fleet_api.tesla.vehicle.stream_glue import BleBroadcastStreamGlue, StreamSink
from tesla_fleet_api.teslemetry import EnergySite, Teslemetry, Vehicle
from tesla_fleet_api.teslemetry.energysite import TeslemetryEnergySite
from teslemetry_stream import TeslemetryStream, TeslemetryStreamAuthenticationError
from teslemetry_stream.const import SseTopic

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.bluetooth import (
    BluetoothReachabilityIntent,
    async_address_reachability_diagnostics,
    async_ble_device_from_address,
)
from homeassistant.components.labs import (
    EventLabsUpdatedData,
    async_is_preview_feature_enabled,
    async_subscribe_preview_feature,
)
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_ADDRESS,
    CONF_HOST,
    CONF_PASSWORD,
    Platform,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import (
    BLE_DISCONNECT_TIMEOUT,
    CHARGE_ON_SOLAR_LOWER_LIMIT_KEY,
    CHARGE_ON_SOLAR_SWITCH_KEY,
    CLIENT_ID,
    CONF_LEGACY_GATEWAY,
    CONF_VIN,
    DOMAIN,
    ISSUE_ENERGY_SITE_NOT_PAIRED,
    ISSUE_GATEWAY_MISMATCH,
    ISSUE_GATEWAY_NOT_FOUND,
    ISSUE_LOCAL_CONTROL_FAILED,
    ISSUE_STREAMING_ALLOWANCE,
    ISSUE_TYPE_BLE_KEY_REJECTED,
    LABS_CHARGE_ON_SOLAR_FEATURE,
    LOGGER,
    POWERWALL_KEY_FILE,
    RSA_PARENT_KEY,
    STREAM_DISCONNECT_GRACE,
    STREAMING_ALLOWANCE_EXCEEDED,
    SUBENTRY_TYPE_ENERGY_SITE,
    SUBENTRY_TYPE_VEHICLE,
    VEHICLE_ISSUE_KEY,
    VEHICLE_ISSUE_LEARN_MORE,
)
from .coordinator import (
    TeslemetryEnergyHistoryCoordinator,
    TeslemetryEnergySiteInfoCoordinator,
    TeslemetryEnergySiteLiveCoordinator,
    TeslemetryLocalComponentsCoordinator,
    TeslemetryLocalStatusCoordinator,
    TeslemetryMetadataCoordinator,
    TeslemetryVehicleDataCoordinator,
    TeslemetryWallConnectorTotalsCoordinator,
)
from .helpers import (
    async_get_ble_parent,
    async_update_device_sw_version,
    create_powerwall_client,
    flatten,
    gateway_issue_id,
)
from .models import (
    TeslemetryChargeOnSolarStore,
    TeslemetryConfigEntry,
    TeslemetryData,
    TeslemetryEnergyData,
    TeslemetryVehicleData,
)
from .services import async_setup_services

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]
_VEHICLE_ISSUE_ID_PATTERN = re.compile(
    f"({'|'.join(map(re.escape, VEHICLE_ISSUE_LEARN_MORE))})_"
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Exact SSE topics the integration consumes. An explicit allowlist keeps a
# new server topic from silently adding traffic or data exposure to HA.
STREAM_TOPICS: Final = (
    SseTopic.STATE,
    SseTopic.VEHICLE_DATA,
    SseTopic.DATA,
    SseTopic.CONNECTIVITY,
    SseTopic.CREDITS,
    SseTopic.LIVE_STATUS,
    SseTopic.SITE_INFO,
    SseTopic.TARIFF_CONTENT_V2,
    SseTopic.ENERGY_TOTALS,
    SseTopic.WALL_CONNECTOR_TOTALS,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Telemetry integration."""
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, "", name="Teslemetry"),
    )
    async_setup_services(hass)
    return True


async def _get_access_token(oauth_session: OAuth2Session) -> str:
    """Get a valid access token, refreshing if necessary."""
    LOGGER.debug(
        "Token valid: %s, expires_at: %s",
        oauth_session.valid_token,
        oauth_session.token.get("expires_at"),
    )
    setup_in_progress = (
        oauth_session.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
    )
    try:
        await oauth_session.async_ensure_token_valid()
    except OAuth2TokenRequestReauthError as err:
        if setup_in_progress:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from err
        # Not in setup: let the coordinator's own OAuth2TokenRequestError
        # handling stop polling and (re)start reauth without tearing
        # down the already-loaded entry.
        oauth_session.config_entry.async_start_reauth(oauth_session.hass)
        raise
    except OAuth2TokenRequestError as err:
        # Recoverable (e.g. 429/5xx). During setup this backs off via the
        # normal ConfigEntryNotReady retry; once loaded, let it propagate so
        # the coordinator treats it as a transient failed update instead.
        if setup_in_progress:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="not_ready_connection_error",
            ) from err
        raise
    except (KeyError, TypeError) as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="token_data_malformed",
        ) from err
    except ClientError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready_connection_error",
        ) from err
    return cast(str, oauth_session.token[CONF_ACCESS_TOKEN])


def _get_subscribed_ids_from_metadata(
    data: dict[str, Any],
) -> tuple[set[str], set[str]]:
    """Return metadata device IDs that have an active subscription."""
    subscribed_vins = {
        vin for vin, info in data["vehicles"].items() if info.get("access")
    }
    subscribed_site_ids = {
        site_id for site_id, info in data["energy_sites"].items() if info.get("access")
    }

    return subscribed_vins, subscribed_site_ids


def _setup_dynamic_discovery(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    metadata_coordinator: TeslemetryMetadataCoordinator,
    known_vins: set[str],
    known_site_ids: set[str],
    polling_vins: set[str],
) -> None:
    """Set up reloads for subscription changes and vehicles able to stream."""

    @callback
    def _handle_metadata_update() -> None:
        """Handle metadata coordinator update - detect subscription changes."""
        data = metadata_coordinator.data
        if not data:
            return

        current_vins, current_site_ids = _get_subscribed_ids_from_metadata(data)

        added_vins = current_vins - known_vins
        removed_vins = known_vins - current_vins
        added_sites = current_site_ids - known_site_ids
        removed_sites = known_site_ids - current_site_ids
        # A vehicle only registers its streaming fields during setup. None means
        # the fleet status is unknown, which is not a change worth a reload.
        streamable_vins = {
            vin
            for vin in polling_vins
            if data["vehicles"].get(vin, {}).get("polling") is False
        }

        if (
            added_vins
            or removed_vins
            or added_sites
            or removed_sites
            or streamable_vins
        ):
            LOGGER.info(
                "Tesla subscription or streaming changes detected "
                "(added vehicles: %s, removed vehicles: %s, "
                "added energy sites: %s, removed energy sites: %s, "
                "vehicles now able to stream: %s), "
                "reloading integration",
                added_vins or "none",
                removed_vins or "none",
                added_sites or "none",
                removed_sites or "none",
                streamable_vins or "none",
            )
            polling_vins.difference_update(streamable_vins)
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(
        metadata_coordinator.async_add_listener(_handle_metadata_update)
    )


def _async_update_vehicle_repairs(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    vins: set[str],
    vehicle_metadata: dict[str, Any],
) -> None:
    """Create repair issues for vehicle metadata issues and delete all others."""
    with ir.async_refresh_issues(
        hass,
        DOMAIN,
        issue_id_pattern=_VEHICLE_ISSUE_ID_PATTERN,
        config_entry_id=entry.entry_id,
    ):
        for vin in vins:
            info = vehicle_metadata.get(vin, {})
            issue_type = info.get("issue")
            if not info.get("access") or issue_type not in VEHICLE_ISSUE_LEARN_MORE:
                continue
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"{issue_type}_{entry.entry_id}_{vin}",
                config_entry_id=entry.entry_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=issue_type,
                translation_placeholders={"vehicle": info.get("name") or vin},
                learn_more_url=VEHICLE_ISSUE_LEARN_MORE[issue_type],
                data={
                    "entry_id": entry.entry_id,
                    "vin": vin,
                    "issue_type": issue_type,
                    "vehicle": info.get("name") or vin,
                },
            )


def _setup_vehicle_repairs(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    metadata_coordinator: TeslemetryMetadataCoordinator,
    vins: set[str],
    vehicle_metadata: dict[str, Any],
) -> None:
    """Track vehicle metadata issues and keep repair issues in sync."""

    _async_update_vehicle_repairs(hass, entry, vins, vehicle_metadata)

    @callback
    def _handle_metadata_update() -> None:
        """Re-evaluate vehicle repair issues when metadata changes."""
        data = metadata_coordinator.data
        if not data:
            return
        _async_update_vehicle_repairs(hass, entry, vins, data["vehicles"])

    entry.async_on_unload(
        metadata_coordinator.async_add_listener(_handle_metadata_update)
    )


def _setup_energy_site_repairs(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    metadata_coordinator: TeslemetryMetadataCoordinator,
    energysites: list[TeslemetryEnergyData],
) -> None:
    """Keep a repair issue for each battery site signed commands cannot reach."""

    @callback
    def _handle_metadata_update() -> None:
        """Re-evaluate energy site repair issues when metadata changes."""
        with ir.async_refresh_issues(
            hass,
            DOMAIN,
            issue_id_pattern=f"{ISSUE_ENERGY_SITE_NOT_PAIRED}_",
            config_entry_id=entry.entry_id,
        ):
            for energysite in energysites:
                if (
                    not energysite.can_local_control
                    or energysite.signed_commands_available(metadata_coordinator.data)
                ):
                    continue
                placeholders = {
                    "site": energysite.device["name"],
                    "link": f"{energysite.device['configuration_url']}/setup",
                }
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    f"{ISSUE_ENERGY_SITE_NOT_PAIRED}_{entry.entry_id}_{energysite.id}",
                    config_entry_id=entry.entry_id,
                    is_fixable=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_ENERGY_SITE_NOT_PAIRED,
                    translation_placeholders=placeholders,
                    data={
                        "entry_id": entry.entry_id,
                        "site_id": energysite.id,
                        **placeholders,
                    },
                )

    _handle_metadata_update()
    entry.async_on_unload(
        metadata_coordinator.async_add_listener(_handle_metadata_update)
    )


# Two failure shapes must be caught to fall back to cloud control: the library
# wraps existing-key failures in PrivateKeyError, the create-race path raises raw errors.
_BLE_KEY_ERRORS: Final = (
    OSError,
    ValueError,
    AssertionError,
    TypeError,
    PrivateKeyError,
)


async def _async_resolve_vehicle_api(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    vin: str,
    vehicle_name: str,
    cloud_vehicle: Vehicle,
    subentry: ConfigSubentry | None,
) -> tuple[Vehicle | VehicleRouter, VehicleBluetooth | None]:
    """Return the API a vehicle's platforms should call, and its Bluetooth backend."""
    if subentry is None:
        return cloud_vehicle, None
    address: str = subentry.data[CONF_ADDRESS]

    # A bad BLE key file for one vehicle must not tear down the whole entry.
    try:
        parent = await async_get_ble_parent(hass)
    except _BLE_KEY_ERRORS:
        LOGGER.warning(
            "Failed to load the Bluetooth key for vehicle %s; "
            "falling back to cloud control",
            vin,
            exc_info=True,
        )
        return cloud_vehicle, None
    # disable keep alive to allow vehicles to sleep
    bluetooth_vehicle = parent.vehicles.createBluetooth(
        vin,
        confirmation="verify",
        raise_unconfirmed=False,
        keepalive_interval=None,
    )

    @callback
    def _in_range() -> bool:
        """Report whether the vehicle is currently reachable over Bluetooth."""
        device = async_ble_device_from_address(hass, address, connectable=True)
        if device is None:
            LOGGER.debug(
                "Vehicle %s is not reachable over Bluetooth, using cloud: %s",
                vin,
                async_address_reachability_diagnostics(
                    hass, address, BluetoothReachabilityIntent.CONNECTION
                ),
            )
            return False
        # The library never refreshes the BLE handle, so set it here while it is known fresh.
        bluetooth_vehicle.set_device(device)
        return True

    issue_id = f"{ISSUE_TYPE_BLE_KEY_REJECTED}_{entry.entry_id}_{vin}"

    @callback
    def _on_result(err: BaseException | None, backend: Any, method: str) -> bool:
        """Raise or clear the key rejected repair from Bluetooth command outcomes."""
        if backend is bluetooth_vehicle:
            if err is None:
                ir.async_delete_issue(hass, DOMAIN, issue_id)
            elif is_key_rejected(err):
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_TYPE_BLE_KEY_REJECTED,
                    translation_placeholders={"vehicle": vehicle_name},
                    data={
                        "issue_type": ISSUE_TYPE_BLE_KEY_REJECTED,
                        "entry_id": entry.entry_id,
                        "subentry_id": subentry.subentry_id,
                    },
                )
        return err is None or is_failover_safe(err)

    return (
        VehicleRouter(
            bluetooth_vehicle, cloud_vehicle, health=_in_range, on_result=_on_result
        ),
        bluetooth_vehicle,
    )


def _find_energy_subentry_id(entry: TeslemetryConfigEntry, site_id: int) -> str | None:
    """Return the user-added local-control subentry id bound to site_id, if any."""
    return next(
        (
            subentry.subentry_id
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_ENERGY_SITE
            and subentry.unique_id == str(site_id)
        ),
        None,
    )


def _remove_stale_subentries(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    subentry_type: str,
    current_subentry_ids: set[str],
) -> None:
    """Remove subentries of the given type with no matching product."""
    for subentry in list(entry.subentries.values()):
        if (
            subentry.subentry_type == subentry_type
            and subentry.subentry_id not in current_subentry_ids
        ):
            LOGGER.debug("Removing stale subentry %s", subentry.subentry_id)
            hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)


def _prune_energy_subentries(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    scopes: list[Scope],
    products: list[dict[str, Any]],
) -> None:
    """Remove energy-site subentries whose site is no longer on the account."""
    if Scope.ENERGY_DEVICE_DATA not in scopes:
        return
    # Prune on the raw product list; access:false can be transient, not a removal.
    product_site_ids = {
        str(product["energy_site_id"])
        for product in products
        if "energy_site_id" in product
    }
    _remove_stale_subentries(
        hass,
        entry,
        SUBENTRY_TYPE_ENERGY_SITE,
        {
            subentry.subentry_id
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_ENERGY_SITE
            and subentry.unique_id in product_site_ids
        },
    )


async def _async_get_rsa_key_pem(hass: HomeAssistant) -> bytes:
    """Return the integration's RSA private key PEM, generating it if needed."""
    pem: bytes | None = hass.data.get(RSA_PARENT_KEY)
    if pem is None:
        path = hass.config.path(POWERWALL_KEY_FILE)
        await Teslemetry(
            session=async_get_clientsession(hass), access_token=""
        ).get_rsa_private_key(path)
        pem = await hass.async_add_executor_job(Path(path).read_bytes)
        hass.data[RSA_PARENT_KEY] = pem
    return pem


# Both key-load failure shapes (wrapped PrivateKeyError, raw OSError/ValueError) plus
# PowerwallError must be caught to fall back to cloud control.
_LOCAL_CONTROL_ERRORS: Final = (OSError, ValueError, PowerwallError, PrivateKeyError)


async def _async_resolve_local_control(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    battery: bool,
    site_id: int,
    cloud_energy_site: TeslemetryEnergySite,
    gateway_din: str | None,
) -> tuple[bool, str | None, EnergySite | EnergySiteRouter]:
    """Resolve opt-in local control for an energy site."""
    # Only a battery/Powerwall gateway can pair for local (TEDAPI) control.
    if not battery:
        return False, None, cloud_energy_site
    subentry_id = _find_energy_subentry_id(entry, site_id)
    failed_issue_id = f"{ISSUE_LOCAL_CONTROL_FAILED}_{entry.entry_id}_{site_id}"
    if subentry_id is None:
        ir.async_delete_issue(
            hass, DOMAIN, _gateway_mismatch_issue_id(entry.entry_id, site_id)
        )
        ir.async_delete_issue(hass, DOMAIN, failed_issue_id)
        return True, None, cloud_energy_site
    # A local-gateway failure for one site must not tear down the integration.
    try:
        api = await _async_resolve_energy_site_api(
            hass, entry, subentry_id, cloud_energy_site, gateway_din
        )
    except _LOCAL_CONTROL_ERRORS:
        LOGGER.warning(
            "Failed to set up local control for energy site %s; "
            "falling back to cloud control",
            site_id,
            exc_info=True,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            failed_issue_id,
            is_fixable=False,
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry_id,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_LOCAL_CONTROL_FAILED,
            translation_placeholders={
                "site": entry.subentries[subentry_id].title,
                "key_file": POWERWALL_KEY_FILE,
            },
        )
        # Whether the gateway is found is unknown
        ir.async_keep_issue(hass, DOMAIN, gateway_issue_id(entry.entry_id, site_id))
        return True, subentry_id, cloud_energy_site
    ir.async_delete_issue(hass, DOMAIN, failed_issue_id)
    return True, subentry_id, api


def _gateway_mismatch_issue_id(entry_id: str, site_id: int) -> str:
    """Return the repair issue id for a site whose address reaches another gateway."""
    return f"{ISSUE_GATEWAY_MISMATCH}_{entry_id}_{site_id}"


@callback
def _async_check_gateway_din(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    subentry_id: str,
    client: PowerwallClient,
    site_id: int,
    expected_din: str | None,
    din: str | None,
) -> bool:
    """Return whether the connected gateway is the site's own, raising a repair if not."""
    issue_id = _gateway_mismatch_issue_id(entry.entry_id, site_id)
    if not expected_din:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return True
    if din is None:
        return True
    if din == expected_din:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return True
    # A subentry removed since setup is only dropped by the reload it schedules.
    if (subentry := entry.subentries.get(subentry_id)) is None:
        return False
    # Every command re-checks a mismatched gateway, so only the first is a warning.
    LOGGER.log(
        logging.DEBUG
        if ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        else logging.WARNING,
        "Local gateway at %s for energy site %s reports DIN %s instead of %s; "
        "local control will fall back to the cloud",
        client.host,
        site_id,
        din,
        expected_din,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_GATEWAY_MISMATCH,
        translation_placeholders={"site": subentry.title, "host": client.host},
        config_entry_id=entry.entry_id,
        config_subentry_id=subentry_id,
    )
    return False


class GatewayMismatchError(PowerwallError):
    """The saved address answers as another gateway than the energy site's own."""


async def _async_verify_local_gateway(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    subentry_id: str,
    client: PowerwallClient,
    site_id: int,
    expected_din: str | None,
) -> None:
    """Raise unless the gateway at the saved address is the energy site's own."""
    din = await client.connect()
    if not _async_check_gateway_din(
        hass, entry, subentry_id, client, site_id, expected_din, din
    ):
        raise GatewayMismatchError(f"Gateway at {client.host} reports DIN {din}")


async def _async_local_gateway_matches(
    verify_gateway: Callable[[], Awaitable[None]],
) -> bool:
    """Check a gateway first connected by a command before sending it anything."""
    try:
        await verify_gateway()
    except PowerwallError:
        # The command would fail to connect too, so go straight to the cloud.
        return False
    return True


async def _async_resolve_energy_site_api(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    subentry_id: str,
    cloud_energy_site: TeslemetryEnergySite,
    gateway_din: str | None,
) -> EnergySite | EnergySiteRouter:
    """Return the API an energy site's platforms should call."""
    subentry = entry.subentries[subentry_id]
    host = subentry.data.get(CONF_HOST)
    password = subentry.data.get(CONF_PASSWORD)
    if not host or not password:
        return cloud_energy_site

    key_pem = await _async_get_rsa_key_pem(hass)
    powerwall_client = create_powerwall_client(
        hass,
        host,
        password,
        key_pem,
        legacy_gateway=subentry.data.get(CONF_LEGACY_GATEWAY, False),
    )
    try:
        await powerwall_client.connect()
    except PowerwallRateLimitError as err:
        LOGGER.debug(
            "Local gateway for energy site %s is rate limiting: %s",
            cloud_energy_site.energy_site_id,
            err,
        )
        ir.async_delete_issue(
            hass,
            DOMAIN,
            gateway_issue_id(entry.entry_id, cloud_energy_site.energy_site_id),
        )
    except PowerwallError as err:
        # Another device may have taken the old address, so any refusal is a lead.
        powerwall_client = await _async_rediscover_gateway(
            hass, entry, subentry, powerwall_client, cloud_energy_site, key_pem, err
        )
    else:
        ir.async_delete_issue(
            hass,
            DOMAIN,
            gateway_issue_id(entry.entry_id, cloud_energy_site.energy_site_id),
        )
    site_id = cloud_energy_site.energy_site_id
    if not _async_check_gateway_din(
        hass,
        entry,
        subentry_id,
        powerwall_client,
        site_id,
        gateway_din,
        powerwall_client.din,
    ):
        return cloud_energy_site

    verify_gateway = partial(
        _async_verify_local_gateway,
        hass,
        entry,
        subentry_id,
        powerwall_client,
        site_id,
        gateway_din,
    )
    local_energy_site = PowerwallEnergySite(powerwall_client)
    return EnergySiteRouter(
        local_energy_site,
        cloud_energy_site,
        health=partial(_async_local_gateway_matches, verify_gateway),
    )


async def _async_rediscover_gateway(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    subentry: ConfigSubentry,
    stale_client: PowerwallClient,
    cloud_energy_site: TeslemetryEnergySite,
    key_pem: bytes,
    error: PowerwallError,
) -> PowerwallClient:
    """Return a client at the gateway's new address, or the stale client if not found."""
    site_id = cloud_energy_site.energy_site_id
    issue_id = gateway_issue_id(entry.entry_id, site_id)
    try:
        host = await cloud_energy_site.find_gateway_address()
    except (ClientError, TeslaFleetError, TimeoutError) as err:
        LOGGER.debug(
            "Gateway address lookup failed for energy site %s: %s", site_id, err
        )
        host = None
    if host == stale_client.host and not isinstance(error, PowerwallConnectionError):
        # The cloud confirms the address, so the refusing device is the gateway itself.
        LOGGER.warning(
            "Local gateway for energy site %s refused the connection; "
            "commands will fall back to cloud control: %s",
            site_id,
            error,
        )
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return stale_client
    if host and host != stale_client.host:
        client = create_powerwall_client(
            hass,
            host,
            subentry.data[CONF_PASSWORD],
            key_pem,
            legacy_gateway=subentry.data.get(CONF_LEGACY_GATEWAY, False),
        )
        try:
            await client.connect()
        except PowerwallError as err:
            LOGGER.debug(
                "Local gateway for energy site %s unreachable at %s: %s",
                site_id,
                host,
                err,
            )
        else:
            LOGGER.info("Local gateway for energy site %s moved to %s", site_id, host)
            hass.config_entries.async_update_subentry(
                entry, subentry, data={**subentry.data, CONF_HOST: host}
            )
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            return client

    LOGGER.warning(
        "Local gateway for energy site %s could not be found; "
        "commands will fall back to cloud control: %s",
        site_id,
        error,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        # The subentry can be removed while the gateway lookup is awaited
        config_subentry_id=(
            subentry.subentry_id if subentry.subentry_id in entry.subentries else None
        ),
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_GATEWAY_NOT_FOUND,
        translation_placeholders={"site": subentry.title},
        data={"entry_id": entry.entry_id, "subentry_id": subentry.subentry_id},
    )
    return stale_client


async def _async_setup_charge_on_solar(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    scopes: list[Scope],
    vehicles: list[TeslemetryVehicleData],
) -> TeslemetryChargeOnSolarStore | None:
    """Load the charge-on-solar store, or remove its entities when unavailable."""
    if (
        async_is_preview_feature_enabled(hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE)
        and Scope.VEHICLE_CMDS in scopes
    ):
        store = TeslemetryChargeOnSolarStore(hass, entry.entry_id)
        await store.async_load(vehicles)
        return store

    entity_registry = er.async_get(hass)
    for entity_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if (entity_entry.domain, entity_entry.translation_key) in (
            (Platform.SWITCH, CHARGE_ON_SOLAR_SWITCH_KEY),
            (Platform.NUMBER, CHARGE_ON_SOLAR_LOWER_LIMIT_KEY),
        ):
            entity_registry.async_remove(entity_entry.entity_id)
    return None


@callback
def _async_subscribe_charge_on_solar_labs(
    hass: HomeAssistant, entry: TeslemetryConfigEntry
) -> CALLBACK_TYPE:
    """Reload the entry so the charge-on-solar entities follow the Labs toggle."""

    async def _async_handle_labs_update(_event_data: EventLabsUpdatedData) -> None:
        hass.config_entries.async_schedule_reload(entry.entry_id)

    return async_subscribe_preview_feature(
        hass, DOMAIN, LABS_CHARGE_ON_SOLAR_FEATURE, _async_handle_labs_update
    )


async def async_setup_entry(hass: HomeAssistant, entry: TeslemetryConfigEntry) -> None:
    """Set up Teslemetry config."""

    if "token" not in entry.data:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="token_data_malformed",
        )

    implementation = await async_get_config_entry_implementation(hass, entry)
    oauth_session = OAuth2Session(hass, entry, implementation)

    session = async_get_clientsession(hass)

    # Create API connection
    access_token = partial(_get_access_token, oauth_session)
    teslemetry = Teslemetry(
        session=session,
        access_token=access_token,
    )
    # Fetch metadata through the coordinator so it owns the data the platforms
    # read at setup (e.g. per-vehicle config for seat heaters).
    metadata_coordinator = TeslemetryMetadataCoordinator(hass, entry, teslemetry)
    try:
        products_call, _ = await asyncio.gather(
            teslemetry.products(),
            metadata_coordinator.async_config_entry_first_refresh(),
        )
    except InvalidToken as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_invalid_token",
        ) from e
    except LoginRequired as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_login_required",
        ) from e
    except SubscriptionRequired as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_subscription_required",
        ) from e
    except TeslaFleetError as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready_api_error",
        ) from e
    except (ClientError, TimeoutError) as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready_connection_error",
        ) from e

    metadata = metadata_coordinator.data
    scopes = metadata["scopes"]
    region = metadata["region"]
    vehicle_metadata = metadata["vehicles"]
    energy_site_metadata = metadata["energy_sites"]
    products = products_call["response"]

    device_registry = dr.async_get(hass)

    # Create array of classes
    vehicles: list[TeslemetryVehicleData] = []
    energysites: list[TeslemetryEnergyData] = []

    # Create the stream (created lazily for the first eligible vehicle or
    # energy site, so energy-only accounts still open the account stream)
    stream: TeslemetryStream | None = None

    def create_stream() -> TeslemetryStream:
        return TeslemetryStream(
            session,
            access_token,
            server=f"{region.lower()}.teslemetry.com",
            parse_timestamp=True,
            manual=True,
            topics=STREAM_TOPICS,
        )

    # Remember each device identifier we create
    current_devices: set[tuple[str, str]] = set()

    # Track known devices for dynamic discovery (based on metadata access state)
    known_vins, known_site_ids = _get_subscribed_ids_from_metadata(metadata)

    # Energy sites which are gone or no longer set up leave issues to be deleted
    gateway_refresh = ir.async_refresh_issues(
        hass,
        DOMAIN,
        issue_id_pattern=f"{ISSUE_GATEWAY_NOT_FOUND}_",
        config_entry_id=entry.entry_id,
    )
    entry.async_on_unload(gateway_refresh.async_cancel)

    for product in products:
        if (
            "vin" in product
            and vehicle_metadata.get(product["vin"], {}).get("access")
            and Scope.VEHICLE_DEVICE_DATA in scopes
        ):
            vin = product["vin"]
            current_devices.add((DOMAIN, vin))

            # Create stream if required (for first vehicle)
            if not stream:
                stream = create_stream()

            # Remove the protobuff 'cached_data' that we do not use to save memory
            product.pop("cached_data", None)
            vehicle = teslemetry.vehicles.create(vin)
            coordinator = TeslemetryVehicleDataCoordinator(
                hass, entry, vehicle, product
            )
            firmware = vehicle_metadata[vin].get("firmware")
            device = DeviceInfo(
                identifiers={(DOMAIN, vin)},
                manufacturer="Tesla",
                configuration_url=f"https://teslemetry.com/console/vehicle/{vin}",
                name=product["display_name"],
                model=vehicle.model,
                model_id=vin[3],
                serial_number=vin,
                sw_version=firmware,
            )

            # A key issue marks a vehicle that streams once paired, so polling
            # stays with the vehicles that have no key to pair.
            poll = (
                vehicle_metadata[vin].get("polling", False)
                and vehicle_metadata[vin].get("issue") != VEHICLE_ISSUE_KEY
            )

            entry.async_on_unload(
                stream.async_add_listener(
                    create_handle_vehicle_stream(vin, coordinator),
                    {"vin": vin},
                )
            )
            stream_vehicle = stream.get_vehicle(vin)

            # Pairing always stores an address, so the subentry is the Bluetooth switch.
            ble_subentry = next(
                (
                    subentry
                    for subentry in entry.subentries.values()
                    if subentry.subentry_type == SUBENTRY_TYPE_VEHICLE
                    and subentry.data.get(CONF_VIN) == vin
                ),
                None,
            )
            ble_address: str | None = (
                ble_subentry.data[CONF_ADDRESS] if ble_subentry else None
            )
            vehicle_api, ble_api = await _async_resolve_vehicle_api(
                hass,
                entry,
                vin,
                product["display_name"] or vin,
                vehicle,
                ble_subentry,
            )

            if isinstance(vehicle_api, VehicleRouter):
                ble_broadcast_glue = BleBroadcastStreamGlue(
                    vehicle_api.primary, cast(StreamSink, stream_vehicle)
                )
                entry.async_on_unload(ble_broadcast_glue.stop)

            vehicles.append(
                TeslemetryVehicleData(
                    api=vehicle_api,
                    config_entry=entry,
                    coordinator=coordinator,
                    poll=poll,
                    stream=stream,
                    stream_vehicle=stream_vehicle,
                    vin=vin,
                    firmware=firmware or "Unknown",
                    device=device,
                    ble_address=ble_address,
                    ble_api=ble_api,
                )
            )

        elif (
            "energy_site_id" in product
            and Scope.ENERGY_DEVICE_DATA in scopes
            and energy_site_metadata.get(str(product["energy_site_id"]), {}).get(
                "access"
            )
        ):
            site_id = product["energy_site_id"]

            battery = product["components"]["battery"]
            powerwall = battery or product["components"]["solar"]
            wall_connector = "wall_connectors" in product["components"]
            if not powerwall and not wall_connector:
                LOGGER.debug(
                    "Skipping Energy Site %s as it has no components",
                    site_id,
                )
                continue

            # Create stream if required (for first energy site)
            if not stream:
                stream = create_stream()

            current_devices.add((DOMAIN, str(site_id)))
            if wall_connector:
                current_devices |= {
                    (DOMAIN, c["din"]) for c in product["components"]["wall_connectors"]
                }

            energy_site = cast(
                TeslemetryEnergySite, teslemetry.energySites.create(site_id)
            )
            device = DeviceInfo(
                identifiers={(DOMAIN, str(site_id))},
                manufacturer="Tesla",
                configuration_url=f"https://teslemetry.com/console/energy/{site_id}",
                name=product.get("site_name", "Energy Site"),
                serial_number=str(site_id),
            )

            (
                live_coordinator,
                info_coordinator,
                history_coordinator,
                wall_connector_totals_coordinator,
            ) = await _async_setup_energy_site(
                hass,
                entry,
                stream,
                energy_site,
                product,
                site_id,
                powerwall,
                wall_connector,
            )

            (
                can_local_control,
                subentry_id,
                energy_site_api,
            ) = await _async_resolve_local_control(
                hass,
                entry,
                bool(battery),
                site_id,
                energy_site,
                product.get("gateway_id"),
            )

            local_status_coordinator = None
            local_components_coordinator = None
            if isinstance(energy_site_api, EnergySiteRouter):
                local = energy_site_api.primary
                # Local reads must not publish another site's data either.
                verify_gateway = partial(
                    _async_verify_local_gateway,
                    hass,
                    entry,
                    cast(str, subentry_id),
                    local.powerwall,
                    site_id,
                    product.get("gateway_id"),
                )
                info_coordinator.enable_local_polling(local, verify_gateway)
                if live_coordinator is not None:
                    live_coordinator.enable_local_polling(local, verify_gateway)
                local_status_coordinator = TeslemetryLocalStatusCoordinator(
                    hass, entry, local.powerwall, site_id, verify_gateway
                )
                local_components_coordinator = TeslemetryLocalComponentsCoordinator(
                    hass, entry, local.powerwall, site_id, verify_gateway
                )

            energysites.append(
                TeslemetryEnergyData(
                    api=energy_site_api,
                    live_coordinator=live_coordinator,
                    info_coordinator=info_coordinator,
                    history_coordinator=history_coordinator,
                    wall_connector_totals_coordinator=wall_connector_totals_coordinator,
                    id=site_id,
                    device=device,
                    can_local_control=can_local_control,
                    subentry_id=subentry_id,
                    local_status_coordinator=local_status_coordinator,
                    local_components_coordinator=local_components_coordinator,
                )
            )

    gateway_refresh.async_finish()

    # A config that is still refused returns its repair when it is sent again below
    ir.async_refresh_issues(
        hass,
        DOMAIN,
        issue_id_pattern=f"{ISSUE_STREAMING_ALLOWANCE}_",
        config_entry_id=entry.entry_id,
    ).async_finish()

    # Run all first refreshes
    await asyncio.gather(
        *(
            async_setup_stream(hass, entry, vehicle)
            for vehicle in vehicles
            if not vehicle.poll
        ),
        *(
            vehicle.coordinator.async_config_entry_first_refresh()
            for vehicle in vehicles
            if vehicle.poll
        ),
        *(_async_refresh_energy_site(energysite) for energysite in energysites),
    )

    # Setup energy devices with models, versions, and listeners
    for energysite in energysites:
        async_setup_energy_device(hass, entry, energysite, device_registry)

    # Remove devices that are no longer present
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        if not any(
            identifier in current_devices for identifier in device_entry.identifiers
        ):
            LOGGER.debug("Removing stale device %s", device_entry.id)
            device_registry.async_remove_device(device_entry.id)

    _prune_energy_subentries(hass, entry, scopes, products)

    charge_on_solar_store = await _async_setup_charge_on_solar(
        hass, entry, scopes, vehicles
    )

    entry.runtime_data = TeslemetryData(
        vehicles=vehicles,
        energysites=energysites,
        scopes=scopes,
        stream=stream,
        metadata_coordinator=metadata_coordinator,
        charge_on_solar_store=charge_on_solar_store,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _setup_subentry_change_reload(hass, entry)

    _setup_dynamic_discovery(
        hass,
        entry,
        metadata_coordinator,
        known_vins,
        known_site_ids,
        {
            vehicle.vin
            for vehicle in vehicles
            if vehicle_metadata[vehicle.vin].get("polling")
        },
    )

    _setup_vehicle_repairs(
        hass,
        entry,
        metadata_coordinator,
        {vehicle.vin for vehicle in vehicles},
        vehicle_metadata,
    )

    _setup_energy_site_repairs(hass, entry, metadata_coordinator, energysites)

    entry.async_on_unload(_async_subscribe_charge_on_solar_labs(hass, entry))

    if stream:
        entry.async_on_unload(stream.close)
        # The stream is the only freshness signal for the energy coordinators, so
        # a dropped connection must mark their entities unavailable rather than
        # leaving stale live/info/tariff data available indefinitely.
        if energysites:
            entry.async_on_unload(
                stream.async_add_connection_listener(
                    create_handle_energy_stream_connection(hass, entry, energysites)
                )
            )

        async def listen() -> None:
            """Listen to the stream, prompting reauth if the token is rejected."""
            try:
                await stream.listen()
            except TeslemetryStreamAuthenticationError:
                entry.async_start_reauth(hass)

        entry.async_create_background_task(hass, listen(), "Teslemetry Stream")


def _setup_subentry_change_reload(
    hass: HomeAssistant, entry: TeslemetryConfigEntry
) -> None:
    """Reload the entry when a subentry is added or removed, or a vehicle's data changes."""

    def _snapshot(updated_entry: TeslemetryConfigEntry) -> dict[str, Any]:
        return {
            subentry_id: dict(subentry.data)
            if subentry.subentry_type == SUBENTRY_TYPE_VEHICLE
            else None
            for subentry_id, subentry in updated_entry.subentries.items()
        }

    known = _snapshot(entry)

    async def _handle_update(
        hass: HomeAssistant, updated_entry: TeslemetryConfigEntry
    ) -> None:
        nonlocal known
        current = _snapshot(updated_entry)
        if known != current:
            hass.config_entries.async_schedule_reload(updated_entry.entry_id)
        # Refresh known so a later update does not re-fire on this same change.
        known = current

    entry.async_on_unload(entry.add_update_listener(_handle_update))


def create_handle_energy_stream_connection(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    energysites: list[TeslemetryEnergyData],
) -> Callable[[bool], None]:
    """Create a stream connection listener for the energy coordinators."""
    cancel_grace: CALLBACK_TYPE | None = None

    @callback
    def cancel_grace_timer() -> None:
        nonlocal cancel_grace
        if cancel_grace is not None:
            cancel_grace()
            cancel_grace = None

    @callback
    def fail_coordinators(_now: datetime) -> None:
        """Fail stream-driven energy coordinators while the stream is down.

        Each subsequent streamed document restores its coordinator via
        async_set_updated_data, so no reload is required on reconnect.
        """
        nonlocal cancel_grace
        cancel_grace = None
        # A drop just before shutdown leaves the timer pending while stopping.
        if hass.is_stopping:
            return
        error = UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="stream_disconnected",
        )
        for energysite in energysites:
            if energysite.live_coordinator is not None:
                energysite.live_coordinator.async_set_update_error(error)
            energysite.info_coordinator.async_set_update_error(error)
            if energysite.history_coordinator is not None:
                energysite.history_coordinator.async_set_update_error(error)
            if energysite.wall_connector_totals_coordinator is not None:
                energysite.wall_connector_totals_coordinator.async_set_update_error(
                    error
                )

    @callback
    def handle_connection(connected: bool) -> None:
        """Fail the energy coordinators if the stream stays down past the grace."""
        nonlocal cancel_grace
        if connected:
            cancel_grace_timer()
            return
        # Stopping cancels the listen task, which reports a disconnect.
        # Failed reconnect attempts must not restart a running grace timer.
        if hass.is_stopping or cancel_grace is not None:
            return
        LOGGER.debug(
            "Teslemetry stream disconnected, waiting %s seconds for it to reconnect",
            STREAM_DISCONNECT_GRACE,
        )
        cancel_grace = async_call_later(
            hass, STREAM_DISCONNECT_GRACE, fail_coordinators
        )

    entry.async_on_unload(cancel_grace_timer)
    return handle_connection


async def _async_setup_energy_site(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    stream: TeslemetryStream,
    energy_site: EnergySite,
    product: dict[str, Any],
    site_id: int,
    powerwall: Any,
    wall_connector: bool,
) -> tuple[
    TeslemetryEnergySiteLiveCoordinator | None,
    TeslemetryEnergySiteInfoCoordinator,
    TeslemetryEnergyHistoryCoordinator | None,
    TeslemetryWallConnectorTotalsCoordinator | None,
]:
    """Cold-read live status, build the energy coordinators, and register listeners."""
    # The stream has no ready boundary, so keep a deterministic REST cold read
    # for setup auth/error handling before switching to listener-driven updates.
    try:
        live_status = (await energy_site.live_status())["response"]
    except InvalidToken as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_invalid_token",
        ) from e
    except LoginRequired as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_login_required",
        ) from e
    except SubscriptionRequired as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_subscription_required",
        ) from e
    except Forbidden as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed_invalid_token",
        ) from e
    except TeslaFleetError as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready_api_error",
        ) from e
    except (ClientError, TimeoutError) as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready_connection_error",
        ) from e

    live_coordinator = (
        TeslemetryEnergySiteLiveCoordinator(
            hass, entry, energy_site, live_status, stream
        )
        if isinstance(live_status, dict)
        else None
    )
    info_coordinator = TeslemetryEnergySiteInfoCoordinator(
        hass, entry, energy_site, product
    )

    # Register before stream.listen() so the opening snapshot cannot be missed.
    stream_energysite = stream.get_energysite(site_id)
    if live_coordinator is not None:
        entry.async_on_unload(
            stream_energysite.listen_LiveStatus(live_coordinator.handle_stream_update)
        )
    entry.async_on_unload(
        stream_energysite.listen_SiteInfo(info_coordinator.handle_site_info)
    )
    entry.async_on_unload(
        stream_energysite.listen_TariffContentV2(
            info_coordinator.handle_tariff_content_v2
        )
    )

    history_coordinator = (
        TeslemetryEnergyHistoryCoordinator(hass, entry, site_id) if powerwall else None
    )
    if history_coordinator is not None:
        entry.async_on_unload(
            stream_energysite.listen_EnergyTotals(
                history_coordinator.handle_stream_update
            )
        )

    wall_connector_totals_coordinator = (
        TeslemetryWallConnectorTotalsCoordinator(hass, entry, site_id)
        if wall_connector
        else None
    )
    if wall_connector_totals_coordinator is not None:
        entry.async_on_unload(
            stream_energysite.listen_WallConnectorTotals(
                wall_connector_totals_coordinator.handle_stream_update
            )
        )

    return (
        live_coordinator,
        info_coordinator,
        history_coordinator,
        wall_connector_totals_coordinator,
    )


async def _async_refresh_energy_site(energysite: TeslemetryEnergyData) -> None:
    """Cold read the site info, then resolve the site timezone it carries."""
    await energysite.info_coordinator.async_config_entry_first_refresh()
    time_zone = energysite.info_coordinator.data.get("installation_time_zone")
    if energysite.local_status_coordinator is not None:
        # A local gateway failure must not block the cloud entities.
        await energysite.local_status_coordinator.async_refresh()
    if energysite.local_components_coordinator is not None:
        await energysite.local_components_coordinator.async_refresh()
    if energysite.history_coordinator is not None:
        await energysite.history_coordinator.async_set_time_zone(time_zone)
    if energysite.wall_connector_totals_coordinator is not None:
        await energysite.wall_connector_totals_coordinator.async_set_time_zone(
            time_zone
        )


async def async_unload_entry(hass: HomeAssistant, entry: TeslemetryConfigEntry) -> None:
    """Unload Teslemetry Config."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    # Release any on-demand Bluetooth link only after platforms unloaded, or the still-loaded entry's backends must keep working.
    for vehicle in entry.runtime_data.vehicles:
        if isinstance(vehicle.api, VehicleRouter):
            try:
                async with asyncio.timeout(BLE_DISCONNECT_TIMEOUT):
                    try:
                        await vehicle.api.primary.disconnect()
                    except (BleakError, TeslaFleetError, TimeoutError) as err:
                        # Swallowed so one stuck link cannot block the
                        # unload, but warn: a leaked BLE connection can
                        # keep the vehicle awake.
                        LOGGER.warning(
                            "Error disconnecting Bluetooth for %s: %s",
                            vehicle.vin,
                            err,
                        )
            except TimeoutError:
                LOGGER.warning(
                    "Bluetooth disconnect for %s timed out after %ss",
                    vehicle.vin,
                    BLE_DISCONNECT_TIMEOUT,
                )
            # Only the running router can observe the key, so its repair ends with it.
            ir.async_delete_issue(
                hass,
                DOMAIN,
                f"{ISSUE_TYPE_BLE_KEY_REJECTED}_{entry.entry_id}_{vehicle.vin}",
            )


async def async_remove_entry(hass: HomeAssistant, entry: TeslemetryConfigEntry) -> None:
    """Remove the stored charge-on-solar settings."""
    await TeslemetryChargeOnSolarStore(hass, entry.entry_id).async_remove()


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: TeslemetryConfigEntry
) -> None:
    """Migrate config entry."""

    if config_entry.version == 1:
        access_token = config_entry.data[CONF_ACCESS_TOKEN]
        session = async_get_clientsession(hass)

        # Convert legacy access token to OAuth tokens using migrate endpoint
        try:
            data = await Teslemetry(session, access_token).migrate_to_oauth(
                CLIENT_ID, hass.config.location_name
            )
        except (ClientError, TypeError) as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed_migration",
            ) from e

        # Add auth_implementation for OAuth2 flow compatibility
        data["auth_implementation"] = DOMAIN

        hass.config_entries.async_update_entry(
            config_entry,
            data=data,
            version=2,
        )


def create_handle_vehicle_stream(
    vin: str, coordinator: TeslemetryVehicleDataCoordinator
) -> Callable[[dict[str, Any]], None]:
    """Create a handle vehicle stream function."""

    def handle_vehicle_stream(data: dict[str, Any]) -> None:
        """Handle vehicle data from the stream."""
        if "vehicle_data" in data:
            LOGGER.debug("Streaming received vehicle data from %s", vin)
            coordinator.async_set_updated_data(flatten(data["vehicle_data"]))
        elif "state" in data:
            LOGGER.debug("Streaming received state from %s", vin)
            coordinator.data["state"] = data["state"]
            coordinator.async_set_updated_data(coordinator.data)

    return handle_vehicle_stream


def async_setup_energy_device(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    energysite: TeslemetryEnergyData,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Set up energy device with models, versions, and listeners."""
    data = energysite.info_coordinator.data
    models = set()
    for component in (
        *data.get("components_gateways", []),
        *data.get("components_batteries", []),
    ):
        if (part_name := component.get("part_name")) and part_name != "Unknown":
            models.add(part_name)
    if models:
        energysite.device.model = ", ".join(sorted(models))

    if version := data.get("version"):
        energysite.device.sw_version = version

    device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id, device_info=energysite.device
    )

    entry.async_on_unload(
        energysite.info_coordinator.async_add_listener(
            create_energy_info_listener(
                hass, energysite.id, entry.entry_id, energysite.info_coordinator
            )
        )
    )


async def async_setup_stream(
    hass: HomeAssistant, entry: TeslemetryConfigEntry, vehicle: TeslemetryVehicleData
) -> None:
    """Set up the stream for a vehicle."""
    entry.async_on_unload(
        vehicle.stream_vehicle.listen_Version(
            create_vehicle_streaming_listener(hass, vehicle.vin, entry.entry_id)
        )
    )

    @callback
    def handle_config_refused(error: str, description: str | None) -> None:
        """Raise a repair when the streaming allowance refuses the config."""
        if error != STREAMING_ALLOWANCE_EXCEEDED:
            return
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_STREAMING_ALLOWANCE}_{vehicle.vin}",
            config_entry_id=entry.entry_id,
            is_fixable=False,
            learn_more_url=f"https://teslemetry.com/console/vehicle/{vehicle.vin}/fields",
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_STREAMING_ALLOWANCE,
            translation_placeholders={"vehicle": vehicle.device["name"] or vehicle.vin},
        )

    entry.async_on_unload(
        vehicle.stream_vehicle.listen_config_refused(handle_config_refused)
    )


def create_vehicle_streaming_listener(
    hass: HomeAssistant, vin: str, config_entry_id: str
) -> Callable[[str | None], None]:
    """Create a listener for vehicle streaming version updates."""

    def handle_version(value: str | None) -> None:
        """Handle version update from stream."""
        if value is not None:
            # Remove build from version (e.g., "2024.44.25 abc123" -> "2024.44.25")
            sw_version = value.split(" ")[0]
            async_update_device_sw_version(hass, vin, config_entry_id, sw_version)

    return handle_version


def create_energy_info_listener(
    hass: HomeAssistant,
    site_id: int,
    config_entry_id: str,
    coordinator: TeslemetryEnergySiteInfoCoordinator,
) -> Callable[[], None]:
    """Create a listener for energy site info coordinator updates."""

    def handle_update() -> None:
        """Handle coordinator update."""
        if version := coordinator.data.get("version"):
            async_update_device_sw_version(hass, str(site_id), config_entry_id, version)

    return handle_update
