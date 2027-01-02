"""The ViCare integration."""

from collections import defaultdict
from contextlib import suppress
import logging
import os

from aiohttp import ClientError
from PyViCare.PyViCare import PyViCare
from PyViCare.PyViCareDeviceConfig import PyViCareDeviceConfig
from PyViCare.PyViCareHeatingDevice import HeatingDevice
from PyViCare.PyViCareOAuthManager import obtain_token_via_basic_auth_pkce
from PyViCare.PyViCareRoomControl import RoomControl
from PyViCare.PyViCareUtils import (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidConfigurationError,
    PyViCareInvalidCredentialsError,
    PyViCareInvalidDataError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
import requests

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_CLIENT_ID, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import (
    config_entry_oauth2_flow,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.config_entry_oauth2_flow import MY_AUTH_CALLBACK_PATH
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.helpers.typing import ConfigType

from .api import ConfigEntryAuth
from .const import (
    DEFAULT_CACHE_DURATION,
    DOMAIN,
    PLATFORMS,
    UNSUPPORTED_DEVICES,
    VICARE_TOKEN_FILENAME,
    VIESSMANN_DEVELOPER_PORTAL,
)
from .coordinator import ViCareCoordinator
from .services import async_setup_services
from .types import ViCareConfigEntry, ViCareData, ViCareDevice
from .utils import (
    get_circuits,
    get_compressors,
    get_device_identifier,
    get_device_name,
    get_device_serial,
    get_rooms,
    has_domestic_hot_water,
)

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: ViCareConfigEntry
) -> None:
    """Migrate old entry."""

    if config_entry.version == 1 and config_entry.minor_version < 2:
        _LOGGER.debug("Migrating ViCare config entry from version 1.1 to 1.2")
        data = {**config_entry.data}
        data.pop("heating_type", None)
        hass.config_entries.async_update_entry(config_entry, data=data, minor_version=2)
        _LOGGER.debug("Migration to version 1.2 successful")

    if config_entry.version == 1 and config_entry.minor_version < 3:
        _LOGGER.debug("Migrating ViCare config entry from version 1.2 to 2.1")
        data = {**config_entry.data}

        client_id = data[CONF_CLIENT_ID]
        username = data[CONF_USERNAME]
        password = data[CONF_PASSWORD]

        await async_import_client_credential(
            hass,
            DOMAIN,
            ClientCredential(client_id, "", username),
        )
        _LOGGER.debug("Imported configured client_id as application credential")

        token_path = hass.config.path(STORAGE_DIR, VICARE_TOKEN_FILENAME)
        token = await hass.async_add_executor_job(
            _obtain_token_and_remove_token_file,
            client_id,
            username,
            password,
            token_path,
        )

        data.pop(CONF_USERNAME)
        data.pop(CONF_PASSWORD)
        data.pop(CONF_CLIENT_ID)

        data["auth_implementation"] = DOMAIN
        data[CONF_TOKEN] = token

        hass.config_entries.async_update_entry(
            config_entry, data=data, version=2, minor_version=1
        )
        if token:
            _LOGGER.debug("Migration to version 2.1 successful (token obtained)")
        else:
            _LOGGER.warning(
                "Migration to version 2.1 complete but token could not be "
                "obtained — re-authentication will be required"
            )

        ir.async_create_issue(
            hass,
            DOMAIN,
            "update_redirect_uri",
            config_entry_id=config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="update_redirect_uri",
            translation_placeholders={
                "viessmann_developer_portal": VIESSMANN_DEVELOPER_PORTAL,
                "redirect_url": MY_AUTH_CALLBACK_PATH,
            },
        )

    if config_entry.version == 1 and config_entry.minor_version == 3:
        # Pre-merge testers were on transient v1.3; promote to v2.1 without re-running.
        hass.config_entries.async_update_entry(config_entry, version=2, minor_version=1)
        _LOGGER.debug("Promoted pre-merge ViCare config entry from 1.3 to 2.1")


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Viessmann ViCare integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ViCareConfigEntry) -> None:
    """Set up from config entry."""
    _LOGGER.debug("Setting up ViCare component")

    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )

    oauth_session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)
    try:
        await oauth_session.async_ensure_token_valid()
    except OAuth2TokenRequestTransientError as err:
        _LOGGER.debug("OAuth2 token refresh failed (transient): %s", err)
        raise ConfigEntryNotReady("Transient error refreshing OAuth2 token") from err
    except (OAuth2TokenRequestReauthError, OAuth2TokenRequestError, KeyError) as err:
        _LOGGER.debug("OAuth2 token validation failed (auth): %s", err)
        raise ConfigEntryAuthFailed(
            "OAuth2 token is invalid, please re-authenticate"
        ) from err
    except ClientError as err:
        _LOGGER.debug("OAuth2 token validation failed (transient): %s", err)
        raise ConfigEntryNotReady("Unable to reach Viessmann auth server") from err

    auth = ConfigEntryAuth(hass, oauth_session)

    try:
        entry.runtime_data = await hass.async_add_executor_job(_setup_vicare_api, auth)
    except (
        PyViCareInvalidConfigurationError,
        PyViCareInvalidCredentialsError,
    ) as err:
        raise ConfigEntryAuthFailed("Authentication failed") from err
    except PyViCareRateLimitError as err:
        # The quota recovers on its own.
        raise ConfigEntryNotReady(
            f"ViCare API rate limit exceeded, resets at {err.limitResetDate}"
        ) from err
    except (
        PyViCareDeviceCommunicationError,
        PyViCareInternalServerError,
        PyViCareInvalidDataError,
        requests.RequestException,
    ) as err:
        # The coordinator treats the same errors as transient.
        raise ConfigEntryNotReady("Unable to reach the ViCare API") from err

    # Group devices by gateway: in viaGateway mode one bulk fetch refreshes
    # every device behind a gateway, so one coordinator serves the gateway.
    devices_by_gateway: dict[str, list[ViCareDevice]] = defaultdict(list)
    for device in entry.runtime_data.devices:
        devices_by_gateway[device.config.getConfig().serial].append(device)

    gateway_count = len(devices_by_gateway)
    coordinators: list[ViCareCoordinator] = []
    for gateway_devices in devices_by_gateway.values():
        representative = gateway_devices[0]
        coordinator = ViCareCoordinator(
            hass,
            entry,
            representative.api,
            representative.config.getConfig(),
            gateway_count,
        )
        for device in gateway_devices:
            device.coordinator = coordinator
        coordinators.append(coordinator)

    for device in entry.runtime_data.devices:
        # Migration can be removed in 2025.4.0
        await async_migrate_devices_and_entities(hass, entry, device)

    for coordinator in coordinators:
        await coordinator.async_config_entry_first_refresh()

    await _async_register_zigbee_gateway_devices(hass, entry)
    await _async_register_parent_devices(hass, entry)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def _async_register_zigbee_gateway_devices(
    hass: HomeAssistant, entry: ViCareConfigEntry
) -> None:
    """Register zigbee gateway devices before their sub-devices are added.

    Zigbee sub-devices link to their gateway through via_device_id, which
    requires the gateway device to already exist when the sub-device is added,
    regardless of platform setup order. The gateway's remaining attributes are
    filled in by its own entity. Sub-devices whose gateway is absent stay
    unlinked, matching the previous via_device behavior.
    """
    device_registry = dr.async_get(hass)
    for device in entry.runtime_data.devices:
        device_serial = device.serial
        # A gateway (main) device has a two-part zigbee serial; its channels add
        # a third part and link back to it.
        if (
            device_serial is None
            or not device_serial.startswith("zigbee-")
            or len(device_serial.split("-", 2)) != 2
        ):
            continue
        gateway_serial = device.config.getConfig().serial
        identifier = f"{gateway_serial}_{device_serial.replace('-', '_')}"
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, identifier)},
        )


def _has_child_devices(device: ViCareDevice) -> bool:
    """Return whether the device can have child devices."""
    if isinstance(device.api, RoomControl):
        return bool(get_rooms(device.api))
    return isinstance(device.api, HeatingDevice)


async def _async_register_parent_devices(
    hass: HomeAssistant, entry: ViCareConfigEntry
) -> None:
    """Register devices before their child devices.

    A room control may have no entity of its own, and a platform may add a
    child entity before any entity of the device itself.
    """
    device_registry = dr.async_get(hass)
    for device in entry.runtime_data.devices:
        if not await hass.async_add_executor_job(_has_child_devices, device):
            continue
        model = device.config.getModel().replace("_", " ")
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, get_device_identifier(device.config, device.serial))},
            name=model,
            manufacturer="Viessmann",
            model=model,
            configuration_url=VIESSMANN_DEVELOPER_PORTAL,
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ViCareConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow removing a device that ViCare no longer reports."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    try:
        return not await hass.async_add_executor_job(
            _is_reported, entry.runtime_data, device_entry.identifiers
        )
    except (
        PyViCareDeviceCommunicationError,
        PyViCareInternalServerError,
        PyViCareInvalidDataError,
        PyViCareRateLimitError,
        requests.RequestException,
    ):
        return False


def _is_reported(data: ViCareData, identifiers: set[tuple[str, str]]) -> bool:
    """Return whether ViCare reports the device, set up or behind an offline gateway."""
    set_up = {
        (device.config.getConfig().serial, device.config.getId())
        for device in data.devices
    }
    skipped = {
        config.getConfig().serial
        for config in get_supported_devices(data.client.devices)
        if (config.getConfig().serial, config.getId()) not in set_up
    }
    if any(_on_gateway(identifiers, serial) for serial in skipped):
        return True
    devices = [
        device
        for device in data.devices
        if _on_gateway(identifiers, device.config.getConfig().serial)
    ]
    return bool(identifiers & _current_device_identifiers(devices))


def _on_gateway(identifiers: set[tuple[str, str]], gateway_serial: str) -> bool:
    """Return whether a registry device belongs to the gateway."""
    return any(
        identifier.startswith(f"{gateway_serial}_") for _, identifier in identifiers
    )


def _current_device_identifiers(devices: list[ViCareDevice]) -> set[tuple[str, str]]:
    """Return the registry identifiers of everything ViCare reports."""
    identifiers: set[tuple[str, str]] = set()
    for device in devices:
        identifier = get_device_identifier(device.config, device.serial)
        identifiers.add((DOMAIN, identifier))
        identifiers.update(
            (DOMAIN, f"{identifier}_room_{room.id}") for room in get_rooms(device.api)
        )
        identifiers.update(
            (DOMAIN, f"{identifier}_circuit_{circuit.id}")
            for circuit in get_circuits(device.api)
        )
        identifiers.update(
            (DOMAIN, f"{identifier}_compressor_{compressor.id}")
            for compressor in get_compressors(device.api)
        )
        if has_domestic_hot_water(device.api):
            identifiers.add((DOMAIN, f"{identifier}_dhw"))
    return identifiers


def _remove_token_file(token_path: str) -> None:
    """Remove legacy token file if it exists."""
    with suppress(FileNotFoundError):
        os.remove(token_path)


def _obtain_token_and_remove_token_file(
    client_id: str, username: str, password: str, token_path: str
) -> dict[str, object]:
    """Obtain an OAuth token and remove the legacy token file."""
    token = obtain_token_via_basic_auth_pkce(client_id, username, password)
    _remove_token_file(token_path)
    return token


def _setup_vicare_api(
    auth: ConfigEntryAuth,
    cache_duration: int = DEFAULT_CACHE_DURATION,
) -> ViCareData:
    """Set up PyVicare API."""
    client = PyViCare()
    client.loadViaGateway(True)
    client.setCacheDuration(cache_duration)
    client.initWithExternalOAuth(auth)

    device_config_list = get_supported_devices(client.devices)
    probed: dict[str, bool] = {}

    # In viaGateway mode each gateway is one bulk fetch per cycle, so the rate
    # limit scales with the number of gateways, not devices. Unreachable
    # gateways are skipped below, so they must not count here either; this has
    # to match the grouping in async_setup_entry.
    gateway_count = len(
        {
            config.getConfig().serial
            for config in _reachable_devices(device_config_list, probed)
        }
    )
    if gateway_count > 1:
        cache_duration = DEFAULT_CACHE_DURATION * gateway_count
        _LOGGER.debug(
            "Found %s gateways, adjusting cache duration to %s",
            gateway_count,
            cache_duration,
        )
        client = PyViCare()
        client.loadViaGateway(True)
        client.setCacheDuration(cache_duration)
        client.initWithExternalOAuth(auth)
        device_config_list = get_supported_devices(client.devices)

    for device in device_config_list:
        _LOGGER.debug(
            "Found device: %s (online: %s)",
            device.getModel(),
            str(device.isOnline()),
        )

    devices = []
    for device_config in _reachable_devices(device_config_list, probed):
        api = device_config.asAutoDetectDevice()
        serial = get_device_serial(api)
        if serial is None and device_config.getId().startswith("zigbee-"):
            # A zigbee device's serial is its id, so a failed read cannot duplicate it.
            serial = device_config.getId()
        devices.append(
            ViCareDevice(
                config=device_config,
                api=api,
                serial=serial,
                name=get_device_name(api),
            )
        )
    if device_config_list and not devices:
        # Offline devices get no entities, and nothing would set them up later.
        raise ConfigEntryNotReady("No ViCare device is online")
    return ViCareData(client=client, devices=devices)


def _reachable_devices(
    device_config_list: list[PyViCareDeviceConfig], probed: dict[str, bool]
) -> list[PyViCareDeviceConfig]:
    """Return the devices to set up, probing each gateway reported offline once.

    The API's online flag is not reliable: a device can be reported offline
    while its gateway keeps delivering current data.
    """
    reachable = []
    for config in device_config_list:
        if not config.isOnline():
            serial = config.getConfig().serial
            if serial not in probed:
                probed[serial] = _gateway_delivers_data(config)
            if not probed[serial]:
                continue
        reachable.append(config)
    return reachable


def _gateway_delivers_data(config: PyViCareDeviceConfig) -> bool:
    """Return whether a fetch from the device's gateway succeeds."""
    try:
        config.asAutoDetectDevice().service.fetch_all_features(config.getConfig())
    except PyViCareDeviceCommunicationError, PyViCareNotSupportedFeatureError:
        return False
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ViCareConfigEntry) -> None:
    """Unload ViCare config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_devices_and_entities(
    hass: HomeAssistant, entry: ViCareConfigEntry, device: ViCareDevice
) -> None:
    """Migrate old entry."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    gateway_serial: str = device.config.getConfig().serial
    device_id = device.config.getId()
    device_serial: str | None = device.serial
    device_model = device.config.getModel()

    old_identifier = gateway_serial
    new_identifier = (
        f"{gateway_serial}_{device_serial if device_serial is not None else device_id}"
    )

    # Migrate devices
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        if (
            device_entry.identifiers == {(DOMAIN, old_identifier)}
            and device_entry.model == device_model
        ):
            _LOGGER.debug(
                "Migrating device %s to new identifier %s",
                device_entry.name,
                new_identifier,
            )
            device_registry.async_update_device(
                device_entry.id,
                serial_number=device_serial,
                new_identifiers={(DOMAIN, new_identifier)},
            )

            # Migrate entities
            for entity_entry in er.async_entries_for_device(
                entity_registry, device_entry.id, True
            ):
                if entity_entry.unique_id.startswith(new_identifier):
                    # already correct, nothing to do
                    continue
                unique_id_parts = entity_entry.unique_id.split("-")
                # replace old prefix `<gateway-serial>`
                # with `<gateways-serial>_<device-serial>`
                unique_id_parts[0] = new_identifier
                # convert climate entity unique id
                # from `<device_identifier>-<circuit_no>`
                # to `<device_identifier>-heating-<circuit_no>`
                if entity_entry.domain == CLIMATE_DOMAIN:
                    unique_id_parts[len(unique_id_parts) - 1] = (
                        f"{entity_entry.translation_key}-"
                        f"{unique_id_parts[len(unique_id_parts) - 1]}"
                    )
                entity_new_unique_id = "-".join(unique_id_parts)

                _LOGGER.debug(
                    "Migrating entity %s to new unique id %s",
                    entity_entry.name,
                    entity_new_unique_id,
                )
                entity_registry.async_update_entity(
                    entity_id=entity_entry.entity_id,
                    new_unique_id=entity_new_unique_id,
                )


def get_supported_devices(
    devices: list[PyViCareDeviceConfig],
) -> list[PyViCareDeviceConfig]:
    """Remove unsupported devices from the list."""
    return [
        device_config
        for device_config in devices
        if device_config.getModel() not in UNSUPPORTED_DEVICES
    ]
