"""Event platform for Bring integration."""

from dataclasses import asdict
from datetime import datetime
from typing import override

from bring_api import (
    ActivityType,
    BringList,
    BringNotificationType,
    BringUserNotificationMessage,
)

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SIGNAL_NOTIFICATION
from .coordinator import (
    BringActivityCoordinator,
    BringConfigEntry,
    BringDataUpdateCoordinator,
)
from .entity import BringBaseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BringConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the event platform."""
    coordinator = config_entry.runtime_data
    lists_added: set[str] = set()

    @callback
    def add_entities() -> None:
        """Add event entities."""
        nonlocal lists_added

        if new_lists := {lst.listUuid for lst in coordinator.data.lists} - lists_added:
            async_add_entities(
                entity
                for bring_list in coordinator.data.lists
                if bring_list.listUuid in new_lists
                for entity in (
                    BringEventEntity(coordinator.activity, bring_list),
                    BringNotificationEventEntity(coordinator.data, bring_list),
                )
            )
            lists_added |= new_lists

    coordinator.data.async_add_listener(add_entities)
    add_entities()


class BringEventEntity(BringBaseEntity, EventEntity):
    """An event entity."""

    _attr_translation_key = "activities"
    coordinator: BringActivityCoordinator

    def __init__(
        self,
        coordinator: BringActivityCoordinator,
        bring_list: BringList,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, bring_list)
        self._attr_unique_id = (
            f"{coordinator.config_entry.unique_id}_{self._list_uuid}_activities"
        )
        self._attr_event_types = [event.name.lower() for event in ActivityType]

    def _async_handle_event(self) -> None:
        """Handle the activity event."""
        if (bring_list := self.coordinator.data.get(self._list_uuid)) is None:
            return
        last_event_triggered = self.state
        if bring_list.activity.timeline and (
            last_event_triggered is None
            or datetime.fromisoformat(last_event_triggered)
            < bring_list.activity.timestamp
        ):
            activity = bring_list.activity.timeline[0]
            attributes = asdict(activity.content)

            attributes["last_activity_by"] = next(
                (
                    x.name
                    for x in bring_list.users.users
                    if x.publicUuid == activity.content.publicUserUuid
                ),
                None,
            )

            self._trigger_event(
                activity.type.name.lower(),
                attributes,
            )
            self.async_write_ha_state()

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return the entity picture to use in the frontend, if any."""

        return (
            f"https://api.getbring.com/rest/v2/bringusers/profilepictures/{public_uuid}"
            if (public_uuid := self.state_attributes.get("publicUserUuid"))
            else super().entity_picture
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks with your device API/library."""
        await super().async_added_to_hass()
        self._async_handle_event()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        self._async_handle_event()
        return super()._handle_coordinator_update()


class BringNotificationEventEntity(BringBaseEntity, EventEntity):
    """Notifications list members send, received by push."""

    _attr_translation_key = "notifications"
    _attr_event_types = [
        notification_type.name.lower()
        for notification_type in BringNotificationType
        if notification_type is not BringNotificationType.LIST_ACTIVITY_STREAM_REACTION
    ]

    def __init__(
        self,
        coordinator: BringDataUpdateCoordinator,
        bring_list: BringList,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, bring_list)
        self._attr_unique_id = (
            f"{coordinator.config_entry.unique_id}_{self._list_uuid}_notifications"
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to notifications."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_NOTIFICATION.format(self.coordinator.config_entry.entry_id),
                self._async_handle_notification,
            )
        )

    @callback
    def _async_handle_notification(self, message: BringUserNotificationMessage) -> None:
        """Trigger an event for a notification on this list."""
        event_type = message.notificationType.name.lower()
        if message.listUuid != self._list_uuid or event_type not in self.event_types:
            return
        self._trigger_event(
            event_type,
            {
                "sender_name": message.senderName,
                "sender_public_uuid": message.senderPublicUuid,
                "items": message.arguments,
            },
        )
        self.async_write_ha_state()
