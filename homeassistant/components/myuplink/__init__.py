"""The myUplink integration."""

from http import HTTPStatus
import logging

from aiohttp import ClientError, ClientResponseError
import jwt
from myuplink import MyUplinkAPI, get_manufacturer, get_model, get_system_name

from homeassistant.components.automation import automations_with_entity
from homeassistant.components.script import scripts_with_entity
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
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
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .api import AsyncConfigEntryAuth
from .const import DOMAIN, OAUTH2_SCOPES
from .coordinator import MyUplinkConfigEntry, MyUplinkDataCoordinator
from .helpers import find_matching_platform, was_sensor_before_zero_limits
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

# Settings that used to be sensors keep their sensor until this release
DEPRECATED_SETTING_SENSORS_BREAK_IN = "2027.7.0"
DEPRECATED_SETTING_SENSOR_ISSUE = "deprecated_setting_sensor_"

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the component."""
    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: MyUplinkConfigEntry
) -> None:
    """Set up myUplink from a config entry."""

    implementation = await async_get_config_entry_implementation(hass, config_entry)

    session = OAuth2Session(hass, config_entry, implementation)
    auth = AsyncConfigEntryAuth(async_get_clientsession(hass), session)

    try:
        await auth.async_get_access_token()
    except ClientResponseError as err:
        if err.status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="config_entry_auth_failed",
            ) from err
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_ready",
        ) from err
    except ClientError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_ready",
        ) from err

    if set(config_entry.data["token"]["scope"].split(" ")) != set(OAUTH2_SCOPES):
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="incorrect_oauth2_scope",
        )

    # Setup MyUplinkAPI and coordinator for data fetch
    api = MyUplinkAPI(auth)
    coordinator = MyUplinkDataCoordinator(hass, config_entry, api)
    await coordinator.async_config_entry_first_refresh()
    config_entry.runtime_data = coordinator

    # Add devices to the device registry, now and when new ones show up
    known_devices: set[str] = set()

    @callback
    def _async_add_new_devices() -> None:
        if not (new_devices := set(coordinator.data.devices) - known_devices):
            return
        known_devices.update(new_devices)
        create_devices(hass, config_entry, coordinator, new_devices)

    _async_add_new_devices()
    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_new_devices))

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    @callback
    def _async_check_on_start(hass: HomeAssistant) -> None:
        _async_check_deprecated_setting_sensors(hass, config_entry)

    config_entry.async_on_unload(async_at_started(hass, _async_check_on_start))

    @callback
    def _async_entity_registry_updated(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        entity_id = event.data["entity_id"]
        if event.data["action"] == "remove":
            affected = any(
                issue.translation_placeholders
                and entity_id
                in (
                    issue.translation_placeholders["entity_id"],
                    issue.translation_placeholders["replacement_entity_id"],
                )
                for issue in _async_get_deprecation_issues(hass, config_entry)
            )
        else:
            affected = (
                event.data["action"] == "update"
                and bool(event.data["changes"].keys() & {"disabled_by", "entity_id"})
                and (entity_entry := er.async_get(hass).async_get(entity_id))
                is not None
                and entity_entry.config_entry_id == config_entry.entry_id
            )
        if affected:
            _async_check_deprecated_setting_sensors(hass, config_entry)

    config_entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, _async_entity_registry_updated
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: MyUplinkConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


@callback
def create_devices(
    hass: HomeAssistant,
    config_entry: MyUplinkConfigEntry,
    coordinator: MyUplinkDataCoordinator,
    device_ids: set[str],
) -> None:
    """Add the given devices to the device registry."""
    device_registry = dr.async_get(hass)

    for system in coordinator.data.systems:
        devices_in_system = [x.id for x in system.devices]
        for device_id, device in coordinator.data.devices.items():
            if device_id in devices_in_system and device_id in device_ids:
                device_registry.async_get_or_create(
                    config_entry_id=config_entry.entry_id,
                    identifiers={(DOMAIN, device_id)},
                    name=get_system_name(system),
                    manufacturer=get_manufacturer(device),
                    model=get_model(device),
                    sw_version=device.firmwareCurrent,
                    serial_number=device.product_serial_number,
                )


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: MyUplinkConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Remove myuplink config entry from a device."""

    myuplink_data = config_entry.runtime_data
    return not device_entry.identifiers.intersection(
        (DOMAIN, device_id) for device_id in myuplink_data.data.devices
    )


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: MyUplinkConfigEntry
) -> None:
    """Migrate old entry."""

    # Use sub(ject) from access_token as unique_id
    if config_entry.version == 1 and config_entry.minor_version == 1:
        token = jwt.decode(
            config_entry.data["token"]["access_token"],
            options={"verify_signature": False},
        )
        uid = token["sub"]
        hass.config_entries.async_update_entry(
            config_entry, unique_id=uid, minor_version=2
        )
        _LOGGER.info(
            "Migration to version %s.%s successful",
            config_entry.version,
            config_entry.minor_version,
        )


@callback
def _async_get_sensor_in_use(
    hass: HomeAssistant, unique_id: str
) -> er.RegistryEntry | None:
    """Return the sensor if it is enabled and an automation or script uses it."""
    entity_registry = er.async_get(hass)
    if (
        (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, unique_id
            )
        )
        and (entity_entry := entity_registry.async_get(entity_id))
        and not entity_entry.disabled
        and (
            automations_with_entity(hass, entity_id)
            or scripts_with_entity(hass, entity_id)
        )
    ):
        return entity_entry
    return None


@callback
def _async_get_deprecation_issues(
    hass: HomeAssistant, config_entry: MyUplinkConfigEntry
) -> list[ir.IssueEntry]:
    """Return the deprecated setting sensor issues of the config entry."""
    return [
        issue
        for issue in ir.async_get(hass).issues.values()
        if issue.domain == DOMAIN
        and issue.config_entry_id == config_entry.entry_id
        and issue.issue_id.startswith(DEPRECATED_SETTING_SENSOR_ISSUE)
    ]


@callback
def _async_check_deprecated_setting_sensors(
    hass: HomeAssistant, config_entry: MyUplinkConfigEntry
) -> None:
    """Raise a repair issue for each deprecated setting sensor still in use."""
    entity_registry = er.async_get(hass)
    # The platforms to look for the replacement on, for each sensor
    platforms: dict[str, tuple[Platform, ...]] = {
        f"{device_id}-{point_id}": (find_matching_platform(device_point),)
        for device_id, point_data in config_entry.runtime_data.data.points.items()
        for point_id, device_point in point_data.items()
        if was_sensor_before_zero_limits(device_point)
    }
    # A poll can leave out a point, so include the sensors that have an issue
    for issue in _async_get_deprecation_issues(hass, config_entry):
        platforms.setdefault(
            issue.issue_id.removeprefix(DEPRECATED_SETTING_SENSOR_ISSUE),
            (Platform.NUMBER, Platform.SWITCH),
        )

    for unique_id, replacement_platforms in platforms.items():
        issue_id = f"{DEPRECATED_SETTING_SENSOR_ISSUE}{unique_id}"
        entity_entry = _async_get_sensor_in_use(hass, unique_id)
        replacement_entity_id = next(
            (
                replacement
                for platform in replacement_platforms
                if (
                    replacement := entity_registry.async_get_entity_id(
                        platform, DOMAIN, unique_id
                    )
                )
            ),
            None,
        )
        if entity_entry is None or replacement_entity_id is None:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            continue

        entity_id = entity_entry.entity_id
        items = []
        for domain, used_by in (
            ("automation", automations_with_entity(hass, entity_id)),
            ("script", scripts_with_entity(hass, entity_id)),
        ):
            for item_id in used_by:
                if item := entity_registry.async_get(item_id):
                    items.append(
                        f"- [{item.name or item.original_name or item_id}]"
                        f"(/config/{domain}/edit/{item.unique_id})"
                    )
                else:
                    items.append(f"- {item_id}")

        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=DEPRECATED_SETTING_SENSORS_BREAK_IN,
            config_entry_id=config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_setting_sensor",
            translation_placeholders={
                "entity_id": entity_id,
                "entity_name": entity_entry.name
                or entity_entry.original_name
                or entity_id,
                "replacement_entity_id": replacement_entity_id,
                "items": "\n".join(items),
            },
        )
