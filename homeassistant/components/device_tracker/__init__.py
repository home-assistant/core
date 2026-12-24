"""Provide functionality to keep track of devices."""

import asyncio
from functools import partial
from typing import Any

from homeassistant.components.labs import (
    EventLabsUpdatedData,
    async_subscribe_preview_feature,
)
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_HOME
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import discovery
from homeassistant.helpers.deprecation import (
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import (
    _DEPRECATED_ATTR_ATTRIBUTES as _DEPRECATED_ATTR_ATTRIBUTES,
    _DEPRECATED_ATTR_BATTERY as _DEPRECATED_ATTR_BATTERY,
    _DEPRECATED_ATTR_DEV_ID as _DEPRECATED_ATTR_DEV_ID,
    _DEPRECATED_ATTR_GPS as _DEPRECATED_ATTR_GPS,
    _DEPRECATED_ATTR_HOST_NAME as _DEPRECATED_ATTR_HOST_NAME,
    _DEPRECATED_ATTR_IN_ZONES as _DEPRECATED_ATTR_IN_ZONES,
    _DEPRECATED_ATTR_IP as _DEPRECATED_ATTR_IP,
    _DEPRECATED_ATTR_LOCATION_NAME as _DEPRECATED_ATTR_LOCATION_NAME,
    _DEPRECATED_ATTR_MAC as _DEPRECATED_ATTR_MAC,
    _DEPRECATED_ATTR_SOURCE_TYPE as _DEPRECATED_ATTR_SOURCE_TYPE,
    _DEPRECATED_ATTR_TRACKING_TYPE as _DEPRECATED_ATTR_TRACKING_TYPE,
    _DEPRECATED_CONF_NEW_DEVICE_DEFAULTS as _DEPRECATED_CONF_NEW_DEVICE_DEFAULTS,
    _DEPRECATED_CONF_SCAN_INTERVAL as _DEPRECATED_CONF_SCAN_INTERVAL,
    _DEPRECATED_CONF_TRACK_NEW as _DEPRECATED_CONF_TRACK_NEW,
    _DEPRECATED_DEFAULT_TRACK_NEW as _DEPRECATED_DEFAULT_TRACK_NEW,
    CONF_ASSOCIATED_ZONE,
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
    DOMAIN,
    ENTITY_ID_FORMAT,
    LOGGER,
    SCAN_INTERVAL,
    DeviceTrackerEntityCapabilityAttribute,
    DeviceTrackerEntityStateAttribute,
    ScannerEntityStateAttribute,
    SourceType,
    TrackerEntityStateAttribute,
    TrackingType,
)
from .entity import (
    CONNECTED_DEVICE_REGISTERED,
    BaseScannerEntity,
    BaseTrackerEntity,
    ConnectedDeviceData,
    ScannerEntity,
    ScannerEntityDescription,
    TrackerEntity,
    TrackerEntityDescription,
)
from .legacy import (
    PLATFORM_SCHEMA,
    PLATFORM_SCHEMA_BASE,
    PLATFORM_TYPE_LEGACY,
    SERVICE_SEE,
    SERVICE_SEE_PAYLOAD_SCHEMA,
    SOURCE_TYPES,
    AsyncSeeCallback,
    DeviceScanner,
    DeviceTracker,
    SeeCallback,
    async_create_platform_type,
    async_setup_integration as async_setup_legacy_integration,
    see,
)

DATA_COMPONENT: HassKey[EntityComponent[BaseTrackerEntity]] = HassKey(DOMAIN)

__all__ = [
    "ATTR_ATTRIBUTES",
    "ATTR_BATTERY",
    "ATTR_DEV_ID",
    "ATTR_GPS",
    "ATTR_HOST_NAME",
    "ATTR_IN_ZONES",
    "ATTR_IP",
    "ATTR_LOCATION_NAME",
    "ATTR_MAC",
    "ATTR_SOURCE_TYPE",
    "ATTR_TRACKING_TYPE",
    "CONF_ASSOCIATED_ZONE",
    "CONF_CONSIDER_HOME",
    "CONF_NEW_DEVICE_DEFAULTS",
    "CONF_SCAN_INTERVAL",
    "CONF_TRACK_NEW",
    "CONNECTED_DEVICE_REGISTERED",
    "DEFAULT_CONSIDER_HOME",
    "DEFAULT_TRACK_NEW",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_SEE",
    "SERVICE_SEE_PAYLOAD_SCHEMA",
    "SOURCE_TYPES",
    "AsyncSeeCallback",
    "BaseScannerEntity",
    "BaseTrackerEntity",
    "ConnectedDeviceData",
    "DeviceScanner",
    "DeviceTrackerEntityCapabilityAttribute",
    "DeviceTrackerEntityStateAttribute",
    "ScannerEntity",
    "ScannerEntityDescription",
    "ScannerEntityStateAttribute",
    "SeeCallback",
    "SourceType",
    "TrackerEntity",
    "TrackerEntityDescription",
    "TrackerEntityStateAttribute",
    "TrackingType",
    "is_on",
    "see",
]


def is_on(hass: HomeAssistant, entity_id: str) -> bool:
    """Return the state if any or a specified device is home."""
    return hass.states.is_state(entity_id, STATE_HOME)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the device tracker."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[BaseTrackerEntity](
        LOGGER, DOMAIN, hass, SCAN_INTERVAL
    )
    component.config = {}
    component.register_shutdown()

    async def _async_zone_presence_detection_changed(
        _event_data: EventLabsUpdatedData,
    ) -> None:
        """Re-resolve the zones of tracker entities."""
        for entity in list(component.entities):
            if isinstance(entity, TrackerEntity):
                entity.async_internal_zone_presence_detection_changed()

    async_subscribe_preview_feature(
        hass,
        ZONE_DOMAIN,
        PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION,
        _async_zone_presence_detection_changed,
    )

    # The tracker is loaded in the async_setup_legacy_integration task so
    # we create a future to avoid waiting on it here so that only
    # async_platform_discovered will have to wait in the rare event
    # a custom component still uses the legacy device tracker discovery.
    tracker_future: asyncio.Future[DeviceTracker] = hass.loop.create_future()

    async def async_platform_discovered(
        p_type: str, info: dict[str, Any] | None
    ) -> None:
        """Load a platform."""
        platform = await async_create_platform_type(hass, config, p_type, {})

        if platform is None:
            return

        if platform.type != PLATFORM_TYPE_LEGACY:
            await component.async_setup_platform(p_type, {}, info)
            return

        tracker = await tracker_future
        await platform.async_setup_legacy(hass, tracker, info)

    discovery.async_listen_platform(hass, DOMAIN, async_platform_discovered)
    #
    # Legacy and platforms load in a non-awaited tracked task
    # to ensure device tracker setup can continue and config
    # entry integrations are not waiting for legacy device
    # tracker platforms to be set up.
    #
    hass.async_create_task(
        async_setup_legacy_integration(hass, config, tracker_future),
        eager_start=True,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up an entry."""
    component: EntityComponent[BaseTrackerEntity] | None = hass.data.get(DOMAIN)

    if component is None:
        component = hass.data[DATA_COMPONENT] = EntityComponent[BaseTrackerEntity](
            LOGGER, DOMAIN, hass
        )
        component.register_shutdown()

    if not await component.async_setup_entry(entry):
        raise ConfigEntryError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="platform_setup_failed",
            translation_placeholders={"platform": entry.domain, "domain": DOMAIN},
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload an entry."""
    await hass.data[DATA_COMPONENT].async_unload_entry(entry)


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
