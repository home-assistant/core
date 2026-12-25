"""Support for SmartThings Cloud."""

import asyncio
from collections.abc import Callable
import contextlib
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, cast

from pysmartthings import (
    Attribute,
    Capability,
    Category,
    ComponentStatus,
    Device,
    DeviceEvent,
    Lifecycle,
    Scene,
    SmartThings,
    SmartThingsAuthenticationFailedError,
    SmartThingsConnectionError,
    SmartThingsError,
    SmartThingsForbiddenError,
    SmartThingsQuotaExceededError,
    SmartThingsSinkError,
    Status,
    Subscription,
)
from pysmartthings.models import HealthStatus

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_TOKEN,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestBaseError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.entity_registry import RegistryEntry, async_migrate_entries
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import Undefined

from .const import (
    BINARY_SENSOR_ATTRIBUTES_TO_CAPABILITIES,
    CONF_INSTALLED_APP_ID,
    CONF_LOCATION_ID,
    CONF_SUBSCRIPTION_ID,
    DOMAIN,
    EVENT_BUTTON,
    HUB_MANUFACTURERS,
    MAIN,
    MANAGE_PLANS_URL,
    OLD_DATA,
    SENSOR_ATTRIBUTES_TO_CAPABILITIES,
    SMARTTHINGS_ACCOUNT_URL,
)

_LOGGER = logging.getLogger(__name__)

TOKEN_CHECK_INTERVAL = timedelta(minutes=1)


def format_zigbee_address(address: str) -> str:
    """Format a zigbee address to be more readable."""
    return ":".join(address.lower()[i : i + 2] for i in range(0, 16, 2))


@dataclass
class SmartThingsData:
    """Define an object to hold SmartThings data."""

    devices: dict[str, FullDevice]
    scenes: dict[str, Scene]
    rooms: dict[str, str]
    client: SmartThings
    subscription_task: asyncio.Task[None]


@dataclass
class FullDevice:
    """Define an object to hold device data."""

    device: Device
    status: dict[str, ComponentStatus]
    online: bool


type SmartThingsConfigEntry = ConfigEntry[SmartThingsData]

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.FAN,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
    Platform.UPDATE,
    Platform.VACUUM,
    Platform.VALVE,
    Platform.WATER_HEATER,
]


def _quota_exceeded_not_ready() -> ConfigEntryNotReady:
    """Build a retryable setup error explaining the quota problem."""
    return ConfigEntryNotReady(
        translation_domain=DOMAIN,
        translation_key="quota_exceeded",
        translation_placeholders={"manage_plans_url": MANAGE_PLANS_URL},
    )


async def _async_fetch_devices(
    client: SmartThings, entry: SmartThingsConfigEntry
) -> tuple[dict[str, str], dict[str, FullDevice], dict[str, Scene]]:
    """Fetch rooms, device status and scenes, translating setup failures."""
    device_status: dict[str, FullDevice] = {}
    try:
        rooms = {
            room.room_id: room.name
            for room in await client.get_rooms(location_id=entry.data[CONF_LOCATION_ID])
        }
        devices = await client.get_devices()
        for device in devices:
            if (
                (main_component := device.components.get(MAIN)) is not None
                and main_component.manufacturer_category is Category.BLUETOOTH_TRACKER
            ):
                device_status[device.device_id] = FullDevice(
                    device=device,
                    status={},
                    online=True,
                )
                continue
            status = process_status(await client.get_device_status(device.device_id))
            online = await client.get_device_health(device.device_id)
            device_status[device.device_id] = FullDevice(
                device=device, status=status, online=online.state == HealthStatus.ONLINE
            )
        scenes = {
            scene.scene_id: scene
            for scene in await client.get_scenes(
                location_id=entry.data[CONF_LOCATION_ID]
            )
        }
    except SmartThingsAuthenticationFailedError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="authentication_failed"
        ) from err
    except SmartThingsConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
    except SmartThingsQuotaExceededError as err:
        raise _quota_exceeded_not_ready() from err
    except SmartThingsForbiddenError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="entitlement_required"
        ) from err
    return rooms, device_status, scenes


async def _async_replace_subscription(
    client: SmartThings, entry: SmartThingsConfigEntry
) -> Subscription:
    """Delete the stale subscription and create a new one, translating failures."""
    if (old_identifier := entry.data.get(CONF_SUBSCRIPTION_ID)) is not None:
        _LOGGER.debug("Trying to delete old subscription %s", old_identifier)
        try:
            await client.delete_subscription(old_identifier)
        except SmartThingsConnectionError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="delete_subscription_error",
                translation_placeholders={"error": str(err)},
            ) from err
        except SmartThingsQuotaExceededError as err:
            raise _quota_exceeded_not_ready() from err
        except SmartThingsAuthenticationFailedError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="authentication_failed"
            ) from err
        except SmartThingsForbiddenError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="entitlement_required"
            ) from err

    _LOGGER.debug("Trying to create a new subscription")
    try:
        subscription = await client.create_subscription(
            entry.data[CONF_LOCATION_ID],
        )
    except SmartThingsQuotaExceededError as err:
        raise _quota_exceeded_not_ready() from err
    except (SmartThingsConnectionError, SmartThingsSinkError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="create_subscription_error",
            translation_placeholders={"error": str(err)},
        ) from err
    except SmartThingsAuthenticationFailedError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="authentication_failed"
        ) from err
    except SmartThingsForbiddenError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="entitlement_required"
        ) from err
    return subscription


async def async_setup_entry(hass: HomeAssistant, entry: SmartThingsConfigEntry) -> None:
    """Initialize config entry which represents an installed SmartApp."""
    # The oauth smartthings entry will have a token, older ones are version 3
    # after migration but still require reauthentication
    if CONF_TOKEN not in entry.data:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="missing_token"
        )
    implementation = await async_get_config_entry_implementation(hass, entry)
    session = OAuth2Session(hass, entry, implementation)

    await session.async_ensure_token_valid()

    client = SmartThings(session=async_get_clientsession(hass))

    async def _refresh_token() -> str:
        await session.async_ensure_token_valid()
        token = session.token[CONF_ACCESS_TOKEN]
        if TYPE_CHECKING:
            assert isinstance(token, str)
        return token

    client.refresh_token_function = _refresh_token

    refresh_failing = False

    # The event stream makes no requests, so nothing else refreshes the token,
    # and SmartThings stops delivering events once it has expired.
    async def _async_keep_token_valid(_: datetime) -> None:
        nonlocal refresh_failing
        try:
            await session.async_ensure_token_valid()
        except (OAuth2TokenRequestBaseError, TimeoutError) as err:
            if not refresh_failing:
                _LOGGER.warning("Error refreshing the token: %s", err)
            refresh_failing = True
        else:
            refresh_failing = False

    entry.async_on_unload(
        async_track_time_interval(hass, _async_keep_token_valid, TOKEN_CHECK_INTERVAL)
    )

    def _handle_max_connections() -> None:
        _LOGGER.debug(
            "We hit the limit of max connections or we could"
            " not remove the old one, so retrying"
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)

    client.max_connections_reached_callback = _handle_max_connections

    def _handle_new_subscription_identifier(identifier: str | None) -> None:
        """Handle a new subscription identifier."""
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_SUBSCRIPTION_ID: identifier,
            },
        )
        if identifier is not None:
            _LOGGER.debug("Updating subscription ID to %s", identifier)
        else:
            _LOGGER.debug("Removing subscription ID")

    client.new_subscription_id_callback = _handle_new_subscription_identifier

    subscription = await _async_replace_subscription(client, entry)
    subscription_id = subscription.subscription_id
    _handle_new_subscription_identifier(subscription_id)

    async def _async_subscribe() -> None:
        try:
            await client.subscribe(
                entry.data[CONF_LOCATION_ID],
                subscription,
            )
        except (
            SmartThingsForbiddenError,
            SmartThingsAuthenticationFailedError,
        ):
            entry.async_start_reauth_if_available(hass)

    subscription_task = entry.async_create_background_task(
        hass,
        _async_subscribe(),
        "smartthings_socket",
    )
    # The task is kept for unload, so asyncio would only report its error then
    subscription_task.add_done_callback(_log_subscription_error)

    rooms, device_status, scenes = await _async_fetch_devices(client, entry)

    device_registry = dr.async_get(hass)
    create_devices(device_registry, device_status, entry, rooms)

    def handle_deleted_device(device_id: str) -> None:
        """Handle a deleted device."""
        dev_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, device_id), entry.entry_id
        )
        if dev_entry is not None:
            device_registry.async_remove_device(dev_entry.id)

    entry.async_on_unload(
        client.add_device_lifecycle_event_listener(
            Lifecycle.DELETE, handle_deleted_device
        )
    )

    entry.runtime_data = SmartThingsData(
        devices={
            device_id: device
            for device_id, device in device_status.items()
            if MAIN in device.status
        },
        client=client,
        scenes=scenes,
        rooms=rooms,
        subscription_task=subscription_task,
    )

    @callback
    def update_button_event_issue(_hass: HomeAssistant) -> None:
        """Raise an issue while something listens to the deprecated button event."""
        issue_id = f"deprecated_button_event_{entry.entry_id}"
        if hass.bus.async_listeners().get(EVENT_BUTTON):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                breaks_in_ha_version="2027.7.0",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="deprecated_button_event",
                config_entry_id=entry.entry_id,
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)

    # Automations arm their triggers before Home Assistant has started
    if any(
        Capability.BUTTON in capabilities
        for device in entry.runtime_data.devices.values()
        for capabilities in device.status.values()
    ):
        entry.async_on_unload(async_at_started(hass, update_button_event_issue))

    def handle_button_press(event: DeviceEvent) -> None:
        """Handle a button press."""
        if (
            event.capability is Capability.BUTTON
            and event.attribute is Attribute.BUTTON
        ):
            update_button_event_issue(hass)
            hass.bus.async_fire(
                EVENT_BUTTON,
                {
                    "component_id": event.component_id,
                    "device_id": event.device_id,
                    "location_id": event.location_id,
                    "value": event.value,
                    "name": entry.runtime_data.devices[event.device_id].device.label,
                    "data": event.data,
                },
            )

    entry.async_on_unload(
        client.add_unspecified_device_event_listener(handle_button_press)
    )

    async def _handle_shutdown(_: Event) -> None:
        """Handle shutdown."""
        await _async_release_subscription(entry, client, subscription_task)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _handle_shutdown)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    for device_entry in device_entries:
        device_id = next(
            identifier[1]
            for identifier in device_entry.identifiers
            if identifier[0] == DOMAIN
        )
        if any(
            device_id.startswith(device_identifier)
            for device_identifier in device_status
        ):
            continue
        device_registry.async_remove_device(device_entry.id)


async def async_unload_entry(
    hass: HomeAssistant, entry: SmartThingsConfigEntry
) -> None:
    """Unload a config entry."""
    await _async_release_subscription(
        entry, entry.runtime_data.client, entry.runtime_data.subscription_task
    )
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


def _log_subscription_error(task: asyncio.Task[None]) -> None:
    """Log why the event stream ended."""
    if not task.cancelled() and (err := task.exception()) is not None:
        _LOGGER.error("SmartThings event stream ended: %s", err, exc_info=err)


async def _async_release_subscription(
    entry: SmartThingsConfigEntry, client: SmartThings, task: asyncio.Task[None]
) -> None:
    """Stop the event stream, then delete its current subscription."""
    # The stream creates a new subscription when its current one is deleted
    if not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    # Reconnects replace the subscription, so the one from the setup may be gone
    if (subscription_id := entry.data.get(CONF_SUBSCRIPTION_ID)) is not None:
        with contextlib.suppress(
            SmartThingsConnectionError,
            SmartThingsQuotaExceededError,
            SmartThingsForbiddenError,
            SmartThingsAuthenticationFailedError,
        ):
            await client.delete_subscription(subscription_id)


async def async_migrate_entry(
    hass: HomeAssistant, entry: SmartThingsConfigEntry
) -> None:
    """Handle config entry migration."""

    if entry.version < 3:
        # We keep the old data around, so we can use that
        # to clean up the webhook in the future
        hass.config_entries.async_update_entry(
            entry, version=3, data={OLD_DATA: dict(entry.data)}
        )

    if entry.minor_version < 2:

        def migrate_entities(entity_entry: RegistryEntry) -> dict[str, Any] | None:
            if entity_entry.domain == BINARY_SENSOR_DOMAIN:
                device_id, attribute = entity_entry.unique_id.split(".")
                if (
                    capability := BINARY_SENSOR_ATTRIBUTES_TO_CAPABILITIES.get(
                        attribute
                    )
                ) is None:
                    return None
                new_unique_id = (
                    f"{device_id}_{MAIN}_{capability}_{attribute}_{attribute}"
                )
                return {
                    "new_unique_id": new_unique_id,
                }
            if entity_entry.domain in {
                COVER_DOMAIN,
                CLIMATE_DOMAIN,
                FAN_DOMAIN,
                LIGHT_DOMAIN,
                LOCK_DOMAIN,
            }:
                return {"new_unique_id": f"{entity_entry.unique_id}_{MAIN}"}
            if entity_entry.domain == SENSOR_DOMAIN:
                delimiter = "." if " " not in entity_entry.unique_id else " "
                if delimiter not in entity_entry.unique_id:
                    return None
                device_id, attribute = entity_entry.unique_id.split(
                    delimiter, maxsplit=1
                )
                if (
                    capability := SENSOR_ATTRIBUTES_TO_CAPABILITIES.get(attribute)
                ) is None:
                    if attribute in {
                        "energy_meter",
                        "power_meter",
                        "deltaEnergy_meter",
                        "powerEnergy_meter",
                        "energySaved_meter",
                    }:
                        return {
                            "new_unique_id": (
                                f"{device_id}_{MAIN}"
                                f"_{Capability.POWER_CONSUMPTION_REPORT}"
                                f"_{Attribute.POWER_CONSUMPTION}"
                                f"_{attribute}"
                            ),
                        }
                    if attribute in {
                        "X Coordinate",
                        "Y Coordinate",
                        "Z Coordinate",
                    }:
                        new_attribute = {
                            "X Coordinate": "x_coordinate",
                            "Y Coordinate": "y_coordinate",
                            "Z Coordinate": "z_coordinate",
                        }[attribute]
                        return {
                            "new_unique_id": (
                                f"{device_id}_{MAIN}"
                                f"_{Capability.THREE_AXIS}"
                                f"_{Attribute.THREE_AXIS}"
                                f"_{new_attribute}"
                            ),
                        }
                    if attribute in {
                        Attribute.MACHINE_STATE,
                        Attribute.COMPLETION_TIME,
                    }:
                        capability = determine_machine_type(
                            hass, entry.entry_id, device_id
                        )
                        if capability is None:
                            return None
                        return {
                            "new_unique_id": (
                                f"{device_id}_{MAIN}"
                                f"_{capability}"
                                f"_{attribute}_{attribute}"
                            ),
                        }
                    return None
                return {
                    "new_unique_id": (
                        f"{device_id}_{MAIN}_{capability}_{attribute}_{attribute}"
                    ),
                }

            if entity_entry.domain == SWITCH_DOMAIN:
                return {
                    "new_unique_id": (
                        f"{entity_entry.unique_id}_{MAIN}"
                        f"_{Capability.SWITCH}"
                        f"_{Attribute.SWITCH}"
                        f"_{Attribute.SWITCH}"
                    ),
                }

            return None

        await async_migrate_entries(hass, entry.entry_id, migrate_entities)
        hass.config_entries.async_update_entry(
            entry,
            minor_version=2,
        )

    if entry.minor_version < 3:
        data = deepcopy(dict(entry.data))
        old_data: dict[str, Any] | None = data.pop(OLD_DATA, None)
        if old_data is not None:
            _LOGGER.info("Found old data during migration")
            client = SmartThings(session=async_get_clientsession(hass))
            access_token = old_data[CONF_ACCESS_TOKEN]
            installed_app_id = old_data[CONF_INSTALLED_APP_ID]
            try:
                app = await client.get_installed_app(access_token, installed_app_id)
                _LOGGER.info("Found old app %s, named %s", app.app_id, app.display_name)
                await client.delete_installed_app(access_token, installed_app_id)
                await client.delete_smart_app(access_token, app.app_id)
            except SmartThingsError as err:
                _LOGGER.warning(
                    "Could not clean up old smart app during migration: %s", err
                )
            else:
                _LOGGER.info("Successfully cleaned up old smart app during migration")
            if CONF_TOKEN not in data:
                data[OLD_DATA] = {CONF_LOCATION_ID: old_data[CONF_LOCATION_ID]}
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            minor_version=3,
        )


def determine_machine_type(
    hass: HomeAssistant,
    entry_id: str,
    device_id: str,
) -> Capability | None:
    """Determine the machine type for a device."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry_id)
    device_entries = [entry for entry in entries if device_id in entry.unique_id]
    for entry in device_entries:
        if Attribute.DISHWASHER_JOB_STATE in entry.unique_id:
            return Capability.DISHWASHER_OPERATING_STATE
        if Attribute.WASHER_JOB_STATE in entry.unique_id:
            return Capability.WASHER_OPERATING_STATE
        if Attribute.DRYER_JOB_STATE in entry.unique_id:
            return Capability.DRYER_OPERATING_STATE
        if Attribute.OVEN_JOB_STATE in entry.unique_id:
            return Capability.OVEN_OPERATING_STATE
    return None


def create_devices(
    device_registry: dr.DeviceRegistry,
    devices: dict[str, FullDevice],
    entry: SmartThingsConfigEntry,
    rooms: dict[str, str],
) -> None:
    """Create devices in the device registry."""
    created_devices: dict[str, dr.DeviceEntry] = {}
    for device in devices.values():
        device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, device.device.device_id)},
            configuration_url=SMARTTHINGS_ACCOUNT_URL,
            name=device.device.label,
        )
        connections: set[tuple[str, str]] = set()
        if device.device.hub is not None:
            device_info.sw_version = device.device.hub.firmware_version
            device_info.model = device.device.hub.hardware_type
            device_info.manufacturer = HUB_MANUFACTURERS.get(
                device.device.hub.hardware_type
            )
            if device.device.hub.mac_address:
                connections.add(
                    (dr.CONNECTION_NETWORK_MAC, device.device.hub.mac_address)
                )
            if device.device.hub.hub_eui:
                connections.add(
                    (
                        dr.CONNECTION_ZIGBEE,
                        format_zigbee_address(device.device.hub.hub_eui),
                    )
                )
        if (ocf := device.device.ocf) is not None:
            device_info.manufacturer = ocf.manufacturer_name
            device_info.model_id = ocf.model_code
            device_info.model = (
                (ocf.model_number.split("|")[0]) if ocf.model_number else None
            )
            device_info.hw_version = ocf.hardware_version
            device_info.sw_version = ocf.firmware_version
        if (viper := device.device.viper) is not None:
            device_info.manufacturer = viper.manufacturer_name
            device_info.model = viper.model_name
            device_info.hw_version = viper.hardware_version
            device_info.sw_version = viper.software_version
        if (zigbee := device.device.zigbee) is not None:
            connections = {(dr.CONNECTION_ZIGBEE, format_zigbee_address(zigbee.eui))}
            if (
                device.device.device_manufacturer_code
                and device_info.manufacturer is Undefined
            ):
                device_info.manufacturer = device.device.device_manufacturer_code
        if (matter := device.device.matter) is not None:
            device_info.hw_version = matter.hardware_version
            device_info.sw_version = matter.software_version
            device_info.serial_number = matter.serial_number
        if (main_component := device.status.get(MAIN)) is not None:
            if (
                device_identification := main_component.get(
                    Capability.SAMSUNG_CE_DEVICE_IDENTIFICATION
                )
            ) is not None:
                device_info.serial_number = cast(
                    str | None, device_identification[Attribute.SERIAL_NUMBER].value
                )
                if device_info.model_id is Undefined:
                    device_info.model_id = cast(
                        str | None, device_identification[Attribute.MODEL_NAME].value
                    )
            if (
                device_status := main_component.get(Capability.SAMSUNG_IM_DEVICESTATUS)
            ) is not None:
                status = cast(dict[str, str], device_status[Attribute.STATUS].value)
                if wifi_mac := status.get("wifiMac"):
                    connections.add((dr.CONNECTION_NETWORK_MAC, wifi_mac))
                if bluetooth_address := status.get("btAddr"):
                    connections.add(
                        (dr.CONNECTION_BLUETOOTH, bluetooth_address.lower())
                    )
        if connections:
            device_info.connections = connections
        if (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, device.device.device_id), entry.entry_id
            )
            is None
        ):
            device_info.suggested_area = (
                rooms.get(device.device.room_id) if device.device.room_id else None
            )
        created_devices[device.device.device_id] = (
            device_registry.async_get_or_create_from_info(
                config_entry_id=entry.entry_id, device_info=device_info
            )
        )

    # Link child devices to their parent in a second pass, so registration is
    # robust to any ordering of parents and children in the device list,
    # including nested hierarchies where a parent is itself a child device.
    for device in devices.values():
        parent_device_id = device.device.parent_device_id
        if parent_device_id and parent_device_id in devices:
            device_registry.async_update_device(
                created_devices[device.device.device_id].id,
                via_device_id=created_devices[parent_device_id].id,
            )


KEEP_CAPABILITY_QUIRK: dict[
    Capability | str, Callable[[dict[Attribute | str, Status]], bool]
] = {
    Capability.DRYER_OPERATING_STATE: (
        lambda status: status[Attribute.SUPPORTED_MACHINE_STATES].value is not None
    ),
    Capability.WASHER_OPERATING_STATE: (
        lambda status: status[Attribute.SUPPORTED_MACHINE_STATES].value is not None
    ),
    Capability.DEMAND_RESPONSE_LOAD_CONTROL: lambda _: True,
    Capability.SAMSUNG_CE_AIR_CONDITIONER_LIGHTING: (
        lambda status: status[Attribute.LIGHTING].value is not None
    ),
    Capability.SAMSUNG_CE_AIR_CONDITIONER_BEEP: (
        lambda status: status[Attribute.BEEP].value is not None
    ),
}


def process_status(status: dict[str, ComponentStatus]) -> dict[str, ComponentStatus]:
    """Remove disabled capabilities from status."""
    if (main_component := status.get(MAIN)) is None:
        return status
    if (
        disabled_components_capability := main_component.get(
            Capability.CUSTOM_DISABLED_COMPONENTS
        )
    ) is not None:
        disabled_components = cast(
            list[str],
            disabled_components_capability[Attribute.DISABLED_COMPONENTS].value,
        )
        if disabled_components is not None:
            for component in disabled_components:
                # Burner components are named burner-06
                # but disabledComponents contain burner-6
                if "burner" in component:
                    burner_id = int(component.split("-")[-1])
                    component = f"burner-0{burner_id}"
                # Don't delete 'lamp' component even when disabled
                if component in status and component != "lamp":
                    del status[component]
    for component_status in status.values():
        process_component_status(component_status)
    return status


def process_component_status(status: ComponentStatus) -> None:
    """Remove disabled capabilities from component status."""
    if (
        disabled_capabilities_capability := status.get(
            Capability.CUSTOM_DISABLED_CAPABILITIES
        )
    ) is not None:
        disabled_capabilities = cast(
            list[Capability | str],
            disabled_capabilities_capability[Attribute.DISABLED_CAPABILITIES].value,
        )
        if disabled_capabilities is not None:
            for capability in disabled_capabilities:
                if capability in status and (
                    capability not in KEEP_CAPABILITY_QUIRK
                    or not KEEP_CAPABILITY_QUIRK[capability](status[capability])
                ):
                    del status[capability]
