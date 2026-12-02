"""Common callbacks for all Home Connect platforms."""

from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import cast

from aiohomeconnect.model import EventKey

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import (
    HomeConnectApplianceCoordinator,
    HomeConnectApplianceData,
    HomeConnectConfigEntry,
)
from .entity import HomeConnectEntity


def should_add_option_entity(
    description: EntityDescription,
    appliance: HomeConnectApplianceData,
    entity_registry: er.EntityRegistry,
    platform: Platform,
) -> bool:
    """Check if the option entity should be added for the appliance.

    This function returns `True` if the option is available in the appliance options
    or if the entity was added in previous loads of this integration.
    """
    description_key = description.key
    return description_key in appliance.options or (
        entity_registry.async_get_entity_id(
            platform, DOMAIN, f"{appliance.info.ha_id}-{description_key}"
        )
        is not None
    )


def _create_option_entities(
    entity_registry: er.EntityRegistry,
    appliance_coordinator: HomeConnectApplianceCoordinator,
    known_entity_unique_ids: dict[str, str],
    get_option_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator, er.EntityRegistry],
        list[HomeConnectEntity],
    ],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the required option entities for the appliances."""
    option_entities_to_add = [
        entity
        for entity in get_option_entities_for_appliance(
            appliance_coordinator, entity_registry
        )
        if entity.unique_id not in known_entity_unique_ids
    ]
    known_entity_unique_ids.update(
        {
            cast(str, entity.unique_id): appliance_coordinator.data.info.ha_id
            for entity in option_entities_to_add
        }
    )
    async_add_entities(option_entities_to_add)


def _create_setting_status_entities(
    appliance_coordinator: HomeConnectApplianceCoordinator,
    known_entity_unique_ids: dict[str, str],
    get_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator], list[HomeConnectEntity]
    ],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the required setting and status entities for the appliances."""
    entities_to_add = [
        entity
        for entity in get_entities_for_appliance(appliance_coordinator)
        if entity.unique_id not in known_entity_unique_ids
    ]
    known_entity_unique_ids.update(
        {
            cast(str, entity.unique_id): appliance_coordinator.data.info.ha_id
            for entity in entities_to_add
        }
    )
    async_add_entities(entities_to_add)


def _handle_paired_or_connected_appliance(
    hass: HomeAssistant,
    entry: HomeConnectConfigEntry,
    known_entity_unique_ids: dict[str, str],
    get_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator], list[HomeConnectEntity]
    ],
    get_option_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator, er.EntityRegistry],
        list[HomeConnectEntity],
    ]
    | None,
    listener_remove_callbacks: dict[str, list[Callable[[], None]]],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Handle a new paired appliance or an appliance that has been connected.

    This function is used to handle connected events also, because some appliances
    don't report any data while they are off because they disconnect themselves
    when they are turned off, so we need to check if the entities have been added
    already or it is the first time we see them when the appliance is connected.
    """
    entities: list[HomeConnectEntity] = []
    entity_registry = er.async_get(hass)
    for appliance_coordinator in entry.runtime_data.appliance_coordinators.values():
        appliance_ha_id = appliance_coordinator.data.info.ha_id
        entities_to_add = [
            entity
            for entity in get_entities_for_appliance(appliance_coordinator)
            if entity.unique_id not in known_entity_unique_ids
        ]
        if get_option_entities_for_appliance:
            entities_to_add.extend(
                entity
                for entity in get_option_entities_for_appliance(
                    appliance_coordinator, entity_registry
                )
                if entity.unique_id not in known_entity_unique_ids
            )

        if not (callbacks_for_appliance := listener_remove_callbacks[appliance_ha_id]):
            callbacks_for_appliance.append(
                appliance_coordinator.async_add_listener(
                    partial(
                        _create_setting_status_entities,
                        appliance_coordinator,
                        known_entity_unique_ids,
                        get_entities_for_appliance,
                        async_add_entities,
                    ),
                    EventKey,
                )
            )
            if get_option_entities_for_appliance:
                _callback = partial(
                    _create_option_entities,
                    entity_registry,
                    appliance_coordinator,
                    known_entity_unique_ids,
                    get_option_entities_for_appliance,
                    async_add_entities,
                )
                for event_key in (
                    EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                    EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                ):
                    callbacks_for_appliance.append(
                        appliance_coordinator.async_add_listener(_callback, event_key)
                    )
        known_entity_unique_ids.update(
            {cast(str, entity.unique_id): appliance_ha_id for entity in entities_to_add}
        )
        entities.extend(entities_to_add)
    async_add_entities(entities)


def _handle_depaired_appliance(
    entry: HomeConnectConfigEntry,
    known_entity_unique_ids: dict[str, str],
    listener_remove_callbacks: dict[str, list[Callable[[], None]]],
) -> None:
    """Handle a removed appliance."""
    for entity_unique_id, appliance_id in known_entity_unique_ids.copy().items():
        if appliance_id not in entry.runtime_data.appliance_coordinators:
            known_entity_unique_ids.pop(entity_unique_id, None)

    for appliance_id in listener_remove_callbacks.copy():
        if appliance_id not in entry.runtime_data.appliance_coordinators:
            for listener in listener_remove_callbacks.pop(appliance_id):
                listener()


def setup_home_connect_entry(
    hass: HomeAssistant,
    entry: HomeConnectConfigEntry,
    get_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator], list[HomeConnectEntity]
    ],
    async_add_entities: AddConfigEntryEntitiesCallback,
    get_option_entities_for_appliance: Callable[
        [HomeConnectApplianceCoordinator, er.EntityRegistry],
        list[HomeConnectEntity],
    ]
    | None = None,
) -> None:
    """Set up the callbacks for paired and depaired appliances."""
    known_entity_unique_ids: dict[str, str] = {}
    listener_remove_callbacks: dict[str, list[Callable[[], None]]] = defaultdict(list)

    @callback
    def _remove_listeners() -> None:
        """Remove the option listeners of appliances that are still paired."""
        for listeners in listener_remove_callbacks.values():
            for listener in listeners:
                listener()

    entry.async_on_unload(_remove_listeners)

    entry.async_on_unload(
        entry.runtime_data.async_add_global_listener(
            partial(
                _handle_paired_or_connected_appliance,
                hass,
                entry,
                known_entity_unique_ids,
                get_entities_for_appliance,
                get_option_entities_for_appliance,
                listener_remove_callbacks,
                async_add_entities,
            ),
            (
                EventKey.BSH_COMMON_APPLIANCE_PAIRED,
                EventKey.BSH_COMMON_APPLIANCE_CONNECTED,
            ),
        )
    )
    entry.async_on_unload(
        entry.runtime_data.async_add_global_listener(
            partial(
                _handle_depaired_appliance,
                entry,
                known_entity_unique_ids,
                listener_remove_callbacks,
            ),
            (EventKey.BSH_COMMON_APPLIANCE_DEPAIRED,),
        )
    )
