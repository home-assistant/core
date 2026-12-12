"""Support for Tuya event entities."""

from dataclasses import dataclass
from typing import override

from tuya_device_handlers.definition.event import (
    EventDefinition,
    get_default_definition,
)
from tuya_device_handlers.device_wrapper.common import DPCodeTypeInformationWrapper
from tuya_device_handlers.device_wrapper.event import (
    Base64Utf8RawEventWrapper,
    Base64Utf8StringEventWrapper,
    BooleanTriggerEventWrapper,
    IntegerUserIdEventWrapper,
    SimpleEventEnumWrapper,
)
from tuya_sharing import CustomerDevice, Manager

from homeassistant.components.event import (
    EventDeviceClass,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import TUYA_DISCOVERY_NEW, DeviceCategory, DPCode
from .coordinator import TuyaConfigEntry
from .entity import TuyaEntity, TuyaEntityDescription


@dataclass(frozen=True)
class TuyaEventEntityDescription(TuyaEntityDescription, EventEntityDescription):
    """Describe a Tuya Event entity."""

    wrapper_class: type[DPCodeTypeInformationWrapper] = SimpleEventEnumWrapper


# All descriptions can be found here. Mostly the Enum data types in the
# default status set of each category (that don't have a set instruction)
# end up being events.
EVENTS: dict[DeviceCategory, tuple[TuyaEventEntityDescription, ...]] = {
    DeviceCategory.JTMSPRO: (
        TuyaEventEntityDescription(
            key=DPCode.ALARM_LOCK,
            translation_key="lock_alarm",
        ),
        TuyaEventEntityDescription(
            key=DPCode.HIJACK,
            translation_key="duress_alarm",
            wrapper_class=BooleanTriggerEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.OPEN_INSIDE,
            translation_key="opened_from_inside",
            wrapper_class=BooleanTriggerEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_APP,
            translation_key="unlock_app",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_BLE,
            translation_key="unlock_ble",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_CARD,
            translation_key="unlock_card",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_FACE,
            translation_key="unlock_face",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_FINGERPRINT,
            translation_key="unlock_fingerprint",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_KEY,
            translation_key="unlock_key",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_PASSWORD,
            translation_key="unlock_password",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_PHONE_REMOTE,
            translation_key="unlock_phone_remote",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.UNLOCK_VOICE_REMOTE,
            translation_key="unlock_voice_remote",
            wrapper_class=IntegerUserIdEventWrapper,
        ),
    ),
    DeviceCategory.SP: (
        # Neither of these reports the doorbell being rung, which is what the
        # doorbell device class stands for; they carry what it sent along
        TuyaEventEntityDescription(
            key=DPCode.ALARM_MESSAGE,
            translation_key="doorbell_message",
            wrapper_class=Base64Utf8StringEventWrapper,
        ),
        TuyaEventEntityDescription(
            key=DPCode.DOORBELL_PIC,
            translation_key="doorbell_picture",
            wrapper_class=Base64Utf8RawEventWrapper,
        ),
    ),
    DeviceCategory.WXKG: (
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE1,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "1"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE2,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "2"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE3,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "3"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE4,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "4"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE5,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "5"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE6,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "6"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE7,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "7"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE8,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "8"},
        ),
        TuyaEventEntityDescription(
            key=DPCode.SWITCH_MODE9,
            device_class=EventDeviceClass.BUTTON,
            translation_key="numbered_button",
            translation_placeholders={"button_number": "9"},
        ),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TuyaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Tuya events dynamically through Tuya discovery."""
    manager = entry.runtime_data.manager

    @callback
    def async_discover_device(device_ids: list[str]) -> None:
        """Discover and add a discovered Tuya binary sensor."""
        entities: list[TuyaEventEntity] = []
        for device_id in device_ids:
            device = manager.device_map[device_id]
            if descriptions := EVENTS.get(device.category):
                entities.extend(
                    TuyaEventEntity(device, manager, description, definition)
                    for description in descriptions
                    if (
                        definition := get_default_definition(
                            device, description.key, description.wrapper_class
                        )
                    )
                )

        async_add_entities(entities)

    async_discover_device([*manager.device_map])

    entry.async_on_unload(
        async_dispatcher_connect(hass, TUYA_DISCOVERY_NEW, async_discover_device)
    )


class TuyaEventEntity(TuyaEntity, EventEntity):
    """Tuya Event Entity."""

    entity_description: TuyaEventEntityDescription

    def __init__(
        self,
        device: CustomerDevice,
        device_manager: Manager,
        description: TuyaEventEntityDescription,
        definition: EventDefinition,
    ) -> None:
        """Init Tuya event entity."""
        super().__init__(device, device_manager, description)
        self._dpcode_wrapper = definition.event_wrapper
        self._attr_event_types = definition.event_wrapper.options

    @override
    async def _process_device_update(
        self,
        updated_status_properties: list[str],
        dp_timestamps: dict[str, int] | None,
    ) -> bool:
        """Called when Tuya device sends an update with updated properties.

        Returns True if the Home Assistant state should be written,
        or False if the state write should be skipped.
        """
        if self._dpcode_wrapper.skip_update(
            self.device, updated_status_properties, dp_timestamps
        ) or not (event_data := self._dpcode_wrapper.read_device_status(self.device)):
            return False

        event_type, event_attributes = event_data
        self._trigger_event(event_type, event_attributes)
        return True
