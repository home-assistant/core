"""Support for Huawei LTE events."""

from collections import defaultdict
from typing import Any, override

from huawei_lte_api.enums.sms import TypeEnum

from homeassistant.components.event import DOMAIN as EVENT_DOMAIN, EventEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HuaweiLteConfigEntry, Router
from .const import CONF_UNAUTHENTICATED_MODE, KEY_SMS_SMS_LIST, SMS_LIST_PAGE_SIZE
from .entity import HuaweiLteBaseEntityWithDevice
from .utils import is_multipart_sms, merge_sms_parts

EVENT_TYPE_RECEIVED = "received"

DELIVERY_REPORT_TYPES = {
    str(TypeEnum.DELIVERY_CONFIRMATION_SUCCESS.value),
    str(TypeEnum.DELIVERY_CONFIRMATION_FAILURE.value),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HuaweiLteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Huawei LTE events."""
    # The SMS inbox requires authentication
    if not config_entry.options.get(CONF_UNAUTHENTICATED_MODE):
        async_add_entities([HuaweiLteSmsReceivedEvent(config_entry.runtime_data)])


def _identity(message: dict[str, Any]) -> tuple[str, str, str, str]:
    """Identify a message; routers may reuse the index of a deleted one."""
    return (
        message["Index"],
        message.get("Date") or "",
        message.get("Phone") or "",
        message.get("Content") or "",
    )


def _sender_and_date(message: dict[str, Any]) -> tuple[str, str]:
    """Return what the parts of a long message have in common."""
    return (message.get("Phone") or "", message.get("Date") or "")


class HuaweiLteSmsReceivedEvent(HuaweiLteBaseEntityWithDevice, EventEntity):
    """Huawei LTE SMS received event."""

    _attr_entity_registry_enabled_default = False
    _attr_event_types = [EVENT_TYPE_RECEIVED]
    _attr_translation_key = "sms_received"
    _unrecorded_attributes = frozenset({"content", "phone"})

    def __init__(self, router: Router) -> None:
        """Initialize."""
        super().__init__(router)
        self._previous_messages: list[dict[str, Any]] | None = None
        self._pending_parts: list[dict[str, Any]] = []

    @property
    @override
    def _device_unique_id(self) -> str:
        """Return unique ID for entity within a router."""
        return "event-sms_received"

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to needed data on add."""
        await super().async_added_to_hass()
        self.router.subscriptions[KEY_SMS_SMS_LIST].append(f"{EVENT_DOMAIN}/sms")

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from needed data on remove."""
        await super().async_will_remove_from_hass()
        # The key is gone if the router turned out not to support the SMS list
        if subscribers := self.router.subscriptions.get(KEY_SMS_SMS_LIST):
            subscribers.remove(f"{EVENT_DOMAIN}/sms")

    @override
    async def async_update(self) -> None:
        """Update is not necessary for event entities."""

    @override
    async def _async_maybe_update(self, config_entry_unique_id: str) -> None:
        """Trigger an event for each new message of our router."""
        if config_entry_unique_id != self.router.config_entry.unique_id:
            return
        data = self.router.data.get(KEY_SMS_SMS_LIST)
        # No data after a failed or unsupported inbox poll
        self._available = data is not None
        # Triggers ignore changes from unavailable, so recover before triggering
        self.async_write_ha_state()
        if data:
            self._process_messages(data["Messages"]["Message"])

    def _process_messages(self, messages: list[dict[str, Any]]) -> None:
        """Compare the inbox to the previous poll and trigger events."""
        # A refresh overlapping a slow inbox poll signals again with the same data
        if messages is self._previous_messages:
            return
        previous, self._previous_messages = self._previous_messages, messages
        if previous is None:
            return

        known = {_identity(message) for message in previous}
        new = [message for message in messages if _identity(message) not in known]
        # Deleting from a full page pulls older messages into it
        if len(previous) >= SMS_LIST_PAGE_SIZE:
            oldest = min(message.get("Date") or "" for message in previous)
            # Parts of a held message share its date, which may be the oldest
            held = {_sender_and_date(part) for part in self._pending_parts}
            new = [
                message
                for message in new
                if (message.get("Date") or "") > oldest
                or (is_multipart_sms(message) and _sender_and_date(message) in held)
            ]

        new = [
            message
            for message in new
            if message.get("SmsType") not in DELIVERY_REPORT_TYPES
        ]
        parts = [message for message in new if is_multipart_sms(message)]
        # Hold a long message until a poll brings no more parts of it
        arriving = {_sender_and_date(part) for part in parts}
        complete = [
            part
            for part in self._pending_parts
            if _sender_and_date(part) not in arriving
        ]
        self._pending_parts = [
            part for part in self._pending_parts if part not in complete
        ] + parts
        singles = [message for message in new if not is_multipart_sms(message)]

        # Only offer the IDs of parts still in the inbox, as routers reuse them
        present = {_identity(message) for message in messages}
        groups: defaultdict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for part in complete:
            groups[_sender_and_date(part)].append(part)
        released = []
        # One long message at a time, as the library drops parts sharing an index
        for group in groups.values():
            ids = {int(part["Index"]) for part in group if _identity(part) in present}
            for message in merge_sms_parts(group):
                message["PartIndexes"] = [i for i in message["PartIndexes"] if i in ids]
                released.append(message)

        for message in sorted(
            merge_sms_parts(singles) + released,
            key=lambda x: (x.get("Date") or "", int(x["Index"])),
        ):
            self._trigger_event(
                EVENT_TYPE_RECEIVED,
                {
                    "sms_id": next(iter(message["PartIndexes"]), None),
                    "sms_ids": message["PartIndexes"],
                    "phone": message.get("Phone"),
                    "content": message.get("Content"),
                    "date": message.get("Date"),
                },
            )
            self.async_write_ha_state()
